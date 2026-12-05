"""The engine's NNUE in PyTorch: input features, the network, and the export to
the .nnue file the C++ engine loads.

The forward pass rounds exactly where the integer network does (activations are
floored to 1/127 steps, hidden weights sit on their integer grids), so the
exported net computes what was trained. parity.py checks that against the
engine itself.

Optionally the layers behind the first one exist several times ("buckets"),
picked by the number of pieces and/or by the material balance of the side to
move (see Buckets). All buckets share the first, large layer. They are exported
as one .nnue file each, which the engine's --net-buckets loads; with a shared
first layer the engine keeps its accumulator when the bucket changes.
"""

import ctypes
import math
import struct
import warnings

import wsl_cuda  # noqa: F401  (must come before torch)

warnings.filterwarnings("ignore", message="Failed to initialize NumPy")
warnings.filterwarnings("ignore", message=".*Sparse.*")   # CSR tensors are labelled "beta"

import torch  # noqa: E402
import torch.nn.functional as F  # noqa: E402

FEATURES = 40960          # HalfKP: 64 king squares x 10 piece kinds x 64 squares
PAD = FEATURES            # index of the all-zero row that pads short positions
FACTOR_ROWS = 640         # (piece kind, square), shared by all king squares
SLOTS = 32                # active features per perspective (at most 30 are real)
RECORD_BYTES = 32         # see dataset_to_bin.cpp

CP_SCALE = 400.0          # network output 1.0 = 400 centipawns
QA = 127                  # activations: 0..127
QB = 64                   # layer 1 and 2 weights (int8)
QB16 = 1024               # layer 3 and output weights (int16)
QFT = QA * 8              # first layer weights (int16), ft_shift = 3
FT_LIMIT = 1.0            # first layer weights; keeps the int16 sum from overflowing
RESULT_UNKNOWN = 2
MATERIAL = (1, 3, 3, 5, 9, 0)   # P N B R Q K, as in the engine's material_balance
ANY_BALANCE = 999


# ---- data -------------------------------------------------------------------

def read_records(path):
    """A .bin file as a [N, 32] uint8 tensor."""
    with open(path, "rb") as f:
        data = bytearray(f.read())
    usable = len(data) - len(data) % RECORD_BYTES
    if usable == 0:
        return torch.empty((0, RECORD_BYTES), dtype=torch.uint8)
    return torch.frombuffer(data, dtype=torch.uint8, count=usable).reshape(-1, RECORD_BYTES)


def decode(records):
    """records [B, 32] uint8 -> dict with the HalfKP features of both
    perspectives (own side first), score, result and piece count. Runs on the
    device the records are on."""
    device = records.device
    batch = records.shape[0]
    sq = torch.arange(64, device=device)

    occupancy = records[:, 0:8].long()
    occupied = ((occupancy[:, sq >> 3] >> (sq & 7)) & 1).bool()           # [B, 64]
    halves = records[:, 8:24]
    codes32 = torch.stack((halves & 15, halves >> 4), dim=2).reshape(batch, 32).long()
    nth = (torch.cumsum(occupied, dim=1) - 1).clamp_(0, 31)
    code = torch.gather(codes32, 1, nth)                                  # meaningful where occupied
    kind, colour = code >> 1, code & 1

    cp = records[:, 24].long() | (records[:, 25].long() << 8)
    cp = cp - ((cp >= 32768).long() << 16)
    stm = records[:, 26].long()
    result = records[:, 27].long()
    result = result - ((result >= 128).long() << 8)

    king = occupied & (kind == 5)
    white_king = (king & (colour == 0)).long().argmax(1, keepdim=True)
    black_king = (king & (colour == 1)).long().argmax(1, keepdim=True)

    real = occupied & (kind != 5)
    white = sq + (kind * 2 + colour + white_king * 10) * 64
    black = (sq ^ 56) + (kind * 2 + (colour ^ 1) + (black_king ^ 56) * 10) * 64
    white = torch.where(real, white, PAD)
    black = torch.where(real, black, PAD)
    # PAD is the largest index, so sorting moves the real features to the front.
    white = torch.sort(white, dim=1).values[:, :SLOTS]
    black = torch.sort(black, dim=1).values[:, :SLOTS]

    black_moves = (stm == 1).unsqueeze(1)
    # own minus opponent material, seen by the side to move
    worth = torch.tensor(MATERIAL, device=device)[kind.clamp(0, 5)]
    sign = torch.where(colour == stm.unsqueeze(1), 1, -1)
    balance = (worth * sign * occupied).sum(1)
    return {
        "balance": balance,
        "own": torch.where(black_moves, black, white),
        "other": torch.where(black_moves, white, black),
        "cp": cp.float(),
        "result": result,
        "pieces": occupied.sum(1),
    }


def bucket_ranges(buckets):
    """The piece counts each bucket covers, as (lowest, highest) from 2 to 32."""
    ranges = []
    for b in range(buckets):
        counts = [n for n in range(2, 33) if ((n - 1) * buckets) // 32 == b]
        ranges.append((counts[0], counts[-1]))
    return ranges


class Buckets:
    """Which output stack a position uses.

      "8" or "count8"        8 groups by the number of pieces
      "signed:-2,1"          by material balance of the side to move: behind
                             (<= -2), about equal (-1..1), ahead (>= 2)
      "abs:1,3"              by the size of the imbalance: 0..1, 2..3, >= 4
      "count4+signed:-2,1"   both: 4 x 3 = 12 stacks

    The numbers after signed:/abs: are the highest balance of each range but
    the last one."""

    def __init__(self, text):
        text = str(text)
        self.text = f"count{text}" if text.isdigit() else text
        self.count, self.kind, self.bounds = 1, None, []
        for part in self.text.split("+"):
            if part.startswith("count"):
                self.count = int(part[5:])
            else:
                kind, _, numbers = part.partition(":")
                if kind not in ("signed", "abs") or not numbers:
                    raise ValueError(f"unknown bucket scheme: {text}")
                self.kind, self.bounds = kind, [int(x) for x in numbers.split(",")]
        if self.bounds != sorted(set(self.bounds)) or not 1 <= self.count <= 31:
            raise ValueError(f"bad bucket scheme: {text}")
        self.balance_groups = len(self.bounds) + 1 if self.kind else 1
        self.total = self.count * self.balance_groups

    def of(self, decoded):
        index = ((decoded["pieces"] - 1) * self.count) // 32
        if not self.kind:
            return index
        balance = decoded["balance"] if self.kind == "signed" else decoded["balance"].abs()
        group = torch.bucketize(balance, torch.tensor(self.bounds, device=balance.device))
        return index * self.balance_groups + group

    def engine_ranges(self):
        """The range of every stack as the engine's --net-buckets writes it."""
        pieces = [f"{lo}-{hi}" for lo, hi in bucket_ranges(self.count)]
        if not self.kind:
            return pieces
        lows = [0 if self.kind == "abs" else -ANY_BALANCE] + [b + 1 for b in self.bounds]
        highs = self.bounds + [ANY_BALANCE]
        mark = "~" if self.kind == "abs" else ""
        return [f"{p}@{mark}{lo}..{hi}" for p in pieces for lo, hi in zip(lows, highs)]


# ---- network ----------------------------------------------------------------

class SumOfRows(torch.autograd.Function):
    """embedding_bag(mode='sum') whose backward pass is written as a sparse
    matrix product. PyTorch's own backward adds half a million rows one by one;
    this is about five times faster on the GPU and gives the same gradient."""

    @staticmethod
    def forward(ctx, table, indices):
        keep = indices != PAD
        rows = torch.arange(indices.shape[0], device=indices.device).unsqueeze(1).expand_as(indices)[keep]
        features = indices[keep]
        order = torch.argsort(features)
        starts = torch.zeros(table.shape[0] + 1, device=indices.device, dtype=torch.long)
        starts[1:] = torch.bincount(features, minlength=table.shape[0]).cumsum(0)
        ctx.transposed = (starts, rows[order], table.shape[0], indices.shape[0])
        return F.embedding_bag(indices, table, mode="sum", padding_idx=PAD)

    @staticmethod
    def backward(ctx, grad):
        starts, rows, features, batch = ctx.transposed
        # features x batch matrix with a 1 wherever the sample has the feature
        uses = torch.sparse_csr_tensor(starts, rows, torch.ones(rows.shape[0], device=grad.device),
                                       (features, batch))
        return torch.sparse.mm(uses, grad), None


def activation(x):
    """clamp(floor(x * 127), 0, 127) / 127, as in the integer network. The
    gradient is that of a clamp with a small leak outside 0..1, so a unit that
    left the range can come back."""
    clamped = x.clamp(0.0, 1.0)
    soft = clamped + 0.05 * (x - clamped)
    hard = torch.floor(clamped * QA + 1e-3) / QA
    return soft + (hard - soft).detach()


def on_grid(w, scale, limit=None):
    """w rounded to its integer grid; the gradient passes straight through."""
    q = torch.round(w * scale)
    if limit is not None:
        q = q.clamp(-limit, limit)
    return w + (q / scale - w).detach()


class Nnue(torch.nn.Module):
    def __init__(self, acc=512, h1=64, h2=32, h3=32, buckets=1, seed=1):
        super().__init__()
        self.sizes = (acc, h1, h2, h3)
        self.buckets = buckets
        generator = torch.Generator().manual_seed(seed)

        def uniform(shape, low, high):
            return torch.rand(shape, generator=generator) * (high - low) + low

        def weights(outputs, inputs):
            bound = 1.0 / math.sqrt(inputs)
            one = uniform((outputs, inputs), -bound, bound)
            return torch.nn.Parameter(one.repeat(buckets, 1, 1))   # all buckets start equal

        def biases(outputs, centred=True):
            one = uniform((outputs,), 0.4, 0.6) if centred else torch.zeros(outputs)
            return torch.nn.Parameter(one.repeat(buckets, 1))

        # Zero: a feature the data never shows contributes nothing.
        self.ft = torch.nn.Parameter(torch.zeros(FEATURES + 1, acc))
        # Learned per (piece, square) from every king square, added into the
        # first layer at export. Rare king squares profit from it.
        self.factor = torch.nn.Parameter(torch.zeros(FACTOR_ROWS + 1, acc))
        self.ft_bias = torch.nn.Parameter(uniform((acc,), 0.4, 0.6))
        self.w1, self.b1 = weights(h1, 2 * acc), biases(h1)
        self.w2, self.b2 = weights(h2, h1), biases(h2)
        self.w3, self.b3 = weights(h3, h2), biases(h3)
        self.w4, self.b4 = weights(1, h3), biases(1, centred=False)

    def accumulate(self, indices):
        """First layer sums for [rows, SLOTS] feature indices. Builds the table
        (own weights + shared ones) once, so pass both perspectives at once."""
        table = torch.cat((self.ft[:FEATURES] + self.factor[:FACTOR_ROWS].repeat(64, 1),
                           torch.zeros_like(self.ft[FEATURES:])))
        return SumOfRows.apply(table, indices) + self.ft_bias

    def _layer(self, x, w, b, bucket, scale, limit):
        outputs, inputs = w.shape[1], w.shape[2]
        wq = on_grid(w, scale, limit).reshape(self.buckets * outputs, inputs)
        bq = on_grid(b, QA * scale).reshape(self.buckets * outputs)
        y = F.linear(x, wq, bq)
        if self.buckets == 1:
            return y
        y = y.reshape(-1, self.buckets, outputs)
        return y.gather(1, bucket.view(-1, 1, 1).expand(-1, 1, outputs)).squeeze(1)

    def forward(self, own, other, bucket):
        """Score for the side to move in units of CP_SCALE centipawns."""
        acc = self.accumulate(torch.cat((own, other)))
        x = activation(torch.cat((acc[:own.shape[0]], acc[own.shape[0]:]), dim=1))
        x = activation(self._layer(x, self.w1, self.b1, bucket, QB, 127))
        x = activation(self._layer(x, self.w2, self.b2, bucket, QB, 127))
        x = activation(self._layer(x, self.w3, self.b3, bucket, QB16, 32767))
        return self._layer(x, self.w4, self.b4, bucket, QB16, 32767).squeeze(1)

    @torch.no_grad()
    def clip_weights(self):
        """Keeps every weight inside what its integer type can hold."""
        self.ft.clamp_(-FT_LIMIT, FT_LIMIT)
        self.factor.clamp_(-FT_LIMIT, FT_LIMIT)
        for w in (self.w1, self.w2):
            w.clamp_(-127 / QB, 127 / QB)
        for w in (self.w3, self.w4):
            w.clamp_(-32767 / QB16, 32767 / QB16)

    # ---- the integer network ------------------------------------------------

    @torch.no_grad()
    def integer_tables(self):
        """Exactly the numbers that go into the .nnue file(s)."""
        def rounded(x, limit, dtype):
            r = torch.sign(x) * torch.floor(torch.abs(x) + 0.5)    # like std::lround
            return r.clamp(-limit, limit).to(dtype)

        coalesced = self.ft[:FEATURES].double() + self.factor[:FACTOR_ROWS].double().repeat(64, 1)
        tables = {
            "ft": rounded(coalesced.clamp(-FT_LIMIT, FT_LIMIT) * QFT, 32767, torch.int16),
            "ft_bias": rounded(self.ft_bias.double() * QFT, 32767, torch.int16),
        }
        for name, w, b, scale, limit, dtype in (
                ("1", self.w1, self.b1, QB, 127, torch.int8),
                ("2", self.w2, self.b2, QB, 127, torch.int8),
                ("3", self.w3, self.b3, QB16, 32767, torch.int16),
                ("4", self.w4, self.b4, QB16, 32767, torch.int16)):
            tables["w" + name] = rounded(w.double() * scale, limit, dtype)
            tables["b" + name] = rounded(b.double() * QA * scale, 2**31 - 1, torch.int32)
        return {k: v.cpu().contiguous() for k, v in tables.items()}

    def export(self, path_for_bucket):
        """Writes one .nnue per bucket; path_for_bucket(b) names it."""
        tables = self.integer_tables()

        def raw(t):
            return ctypes.string_at(t.data_ptr(), t.numel() * t.element_size())

        paths = []
        for b in range(self.buckets):
            path = path_for_bucket(b)
            acc, h1, h2, h3 = self.sizes
            with open(path, "wb") as f:
                f.write(struct.pack("<8I", 0x32554E4E, acc, h1, h2, h3, 3, 6, 10))
                f.write(struct.pack("<f", QA * QB16 / CP_SCALE))
                f.write(raw(tables["ft"]))
                f.write(raw(tables["ft_bias"]))
                for layer in "1234":
                    f.write(raw(tables["w" + layer][b].contiguous()))
                    f.write(raw(tables["b" + layer][b].contiguous()))
            paths.append(path)
        return paths


@torch.no_grad()
def integer_eval(tables, own, other, bucket):
    """The C++ engine's evaluation in centipawns, computed from the exported
    integers (CPU, exact). own/other: [B, SLOTS] feature indices."""
    ft = torch.cat((tables["ft"].long(), torch.zeros(1, tables["ft"].shape[1], dtype=torch.long)))

    def accumulate(indices):
        return ft[indices].sum(1) + tables["ft_bias"].long()

    scale = QA * QB16 / CP_SCALE
    values = []
    for i in range(own.shape[0]):
        k = int(bucket[i])
        x = (torch.cat((accumulate(own[i:i + 1]), accumulate(other[i:i + 1])), dim=1)[0] >> 3).clamp(0, 127)
        for layer, shift in (("1", 6), ("2", 6), ("3", 10)):
            x = ((tables["w" + layer][k].long() @ x + tables["b" + layer][k].long()) >> shift).clamp(0, 127)
        raw = int(tables["w4"][k].long()[0] @ x + tables["b4"][k].long()[0])
        as_float = struct.unpack("f", struct.pack("f", raw / struct.unpack("f", struct.pack("f", scale))[0]))[0]
        values.append(int(as_float))           # the engine truncates toward zero
    return values

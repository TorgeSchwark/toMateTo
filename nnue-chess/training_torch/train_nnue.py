#!/usr/bin/env python3
"""Trains the NNUE on the GPU from the files dataset_to_bin writes.

  ../.venv/bin/python train_nnue.py --data data/NAME --run runs/NAME [options]

The target of a position is its search score turned into a winning chance,
mixed with how its game ended (--eval-share; positions without a result use the
score alone). The best net on the held-out positions is written to
runs/NAME/*.nnue together with how to load it (runs/NAME/net.txt).
"""

import argparse
import csv
import glob
import os
import random
import sys
import time

import nnue_model as nm
import torch


def targets(decoded, eval_share):
    from_score = torch.sigmoid(decoded["cp"] / nm.CP_SCALE)
    known = decoded["result"] != nm.RESULT_UNKNOWN
    from_result = (decoded["result"].float() + 1.0) / 2.0
    return torch.where(known, eval_share * from_score + (1.0 - eval_share) * from_result, from_score)


@torch.no_grad()
def validate(model, records, eval_share, batch):
    """(loss against the mixed target, loss against the score alone, how often
    the net agrees with the score about who is better, outside +-50 cp)."""
    model.eval()
    mixed = score_only = agree = decided = 0.0
    for start in range(0, records.shape[0], batch):
        d = nm.decode(records[start:start + batch])
        out = model(d["own"], d["other"], model.scheme.of(d))
        chance = torch.sigmoid(out)
        mixed += ((chance - targets(d, eval_share)) ** 2).sum().item()
        score_only += ((chance - torch.sigmoid(d["cp"] / nm.CP_SCALE)) ** 2).sum().item()
        clear = d["cp"].abs() > 50
        agree += ((out[clear] > 0) == (d["cp"][clear] > 0)).sum().item()
        decided += clear.sum().item()
    model.train()
    n = max(1, records.shape[0])
    return mixed / n, score_only / n, agree / max(1.0, decided)


def write_net(model, run):
    if model.buckets == 1:
        model.export(lambda b: os.path.join(run, "net.nnue.tmp"))
        os.replace(os.path.join(run, "net.nnue.tmp"), os.path.join(run, "net.nnue"))
        how = f"--net {os.path.abspath(os.path.join(run, 'net.nnue'))}"
    else:
        ranges = model.scheme.engine_ranges()
        names = [os.path.join(run, f"net_{r.replace('-', '_', 1) if '@' not in r else format(i, '02d')}.nnue")
                 for i, r in enumerate(ranges)]
        model.export(lambda b: names[b] + ".tmp")
        for name in names:
            os.replace(name + ".tmp", name)
        how = "--net-buckets " + ",".join(f"{r}:{os.path.abspath(n)}" for r, n in zip(ranges, names))
    with open(os.path.join(run, "net.txt"), "w") as f:
        f.write(how + "\n")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--data", required=True, help="folder with train_*.bin and val.bin")
    p.add_argument("--run", required=True, help="output folder")
    p.add_argument("--arch", default="512,64,32,32", help="first layer, then the three hidden layers")
    p.add_argument("--buckets", default="8", help="output stacks, e.g. 8, 1, signed:-2,1, abs:1,3, count4+signed:-2,1")
    p.add_argument("--epochs", type=float, default=30, help="passes over the training data")
    p.add_argument("--positions", type=float, default=0, help="if set: train on this many positions instead of --epochs")
    p.add_argument("--batch", type=int, default=16384)
    p.add_argument("--lr", type=float, default=1e-3)
    p.add_argument("--final-lr", type=float, default=0.03, help="last learning rate as a share of --lr")
    p.add_argument("--eval-share", type=float, default=0.75, help="share of the search score in the target")
    p.add_argument("--max-val", type=int, default=1_000_000)
    p.add_argument("--reports", type=int, default=60, help="validations (and chances to save) during the run")
    p.add_argument("--patience", type=int, default=-1,
                   help="stop after this many validations without an improvement of --min-delta "
                        "(-1: a quarter of --reports, 0: never)")
    p.add_argument("--min-reports", type=int, default=-1, help="never stop before (-1: 40 %% of --reports)")
    p.add_argument("--min-delta", type=float, default=5e-4, help="improvement that counts, as a share of the loss")
    p.add_argument("--device", default="cuda")
    args = p.parse_args()

    shards = sorted(glob.glob(os.path.join(args.data, "train_*.bin")))
    if not shards:
        sys.exit(f"no train_*.bin in {args.data}")
    sizes = {s: os.path.getsize(s) // nm.RECORD_BYTES for s in shards}
    total = sum(sizes.values())
    val = nm.read_records(os.path.join(args.data, "val.bin"))[:args.max_val]
    if val.shape[0] == 0:
        sys.exit("val.bin is empty: the data has fewer than 1,000,000 lines")
    os.makedirs(args.run, exist_ok=True)

    torch.manual_seed(1)
    random.seed(1)
    torch.set_float32_matmul_precision("high")
    acc, h1, h2, h3 = (int(x) for x in args.arch.split(","))
    scheme = nm.Buckets(args.buckets)
    model = nm.Nnue(acc, h1, h2, h3, scheme.total).to(args.device)
    model.scheme = scheme
    val = val.to(args.device)

    steps = max(1, int((args.positions or args.epochs * total) // args.batch))
    optimizer = torch.optim.Adam(model.parameters(), lr=args.lr, fused=args.device == "cuda")
    schedule = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=steps, eta_min=args.lr * args.final_lr)
    report_every = max(1, steps // args.reports)

    print(f"{total:,} training and {val.shape[0]:,} validation positions, {steps:,} steps of {args.batch}", flush=True)
    log_file = open(os.path.join(args.run, "log.csv"), "w", newline="")
    log = csv.writer(log_file)
    log.writerow(["step", "positions", "train_loss", "val_loss", "val_loss_score_only", "sign_agreement", "lr", "seconds"])

    best, step, running, running_n, started = float("inf"), 0, torch.zeros((), device=args.device), 0, time.time()
    patience = args.reports // 4 if args.patience < 0 else args.patience
    earliest = int(0.4 * args.reports) if args.min_reports < 0 else args.min_reports
    reference, waited, reports, stopped = float("inf"), 0, 0, False
    while step < steps and not stopped:
        for shard in random.sample(shards, len(shards)):
            if step >= steps:
                break
            records = nm.read_records(shard).to(args.device)
            order = torch.randperm(records.shape[0], device=args.device)
            for start in range(0, records.shape[0] - args.batch + 1, args.batch):
                d = nm.decode(records[order[start:start + args.batch]])
                out = model(d["own"], d["other"], scheme.of(d))
                loss = ((torch.sigmoid(out) - targets(d, args.eval_share)) ** 2).mean()
                optimizer.zero_grad(set_to_none=True)
                loss.backward()
                optimizer.step()
                schedule.step()
                model.clip_weights()
                running += loss.detach()
                running_n += 1
                step += 1
                if step % report_every == 0 or step >= steps:
                    mixed, score_only, agreement = validate(model, val, args.eval_share, args.batch)
                    train_loss = (running / running_n).item()
                    running, running_n = torch.zeros((), device=args.device), 0
                    lr_now = schedule.get_last_lr()[0]
                    seconds = time.time() - started
                    mark = ""
                    if mixed < best:
                        best = mixed
                        write_net(model, args.run)
                        torch.save({"model": model.state_dict(), "arch": args.arch, "buckets": scheme.text},
                                   os.path.join(args.run, "model.pt"))
                        mark = "  saved"
                    log.writerow([step, step * args.batch, f"{train_loss:.6f}", f"{mixed:.6f}", f"{score_only:.6f}",
                                  f"{agreement:.4f}", f"{lr_now:.2e}", f"{seconds:.0f}"])
                    log_file.flush()
                    print(f"step {step:>7,}/{steps:,}  train {train_loss:.5f}  val {mixed:.5f}  "
                          f"val(score only) {score_only:.5f}  same side better {100 * agreement:.1f}%  "
                          f"{step * args.batch / max(1e-9, seconds) / 1e6:.2f} M positions/s{mark}", flush=True)
                    # Abbruch, wenn das Netz lange genug nicht dazulernt
                    reports += 1
                    if mixed < reference * (1 - args.min_delta):
                        reference, waited = mixed, 0
                    else:
                        waited += 1
                    if patience and reports >= earliest and waited >= patience:
                        print(f"early stop: no improvement for {waited} validations (best {best:.6f})", flush=True)
                        stopped = True
                        break
                if step >= steps:
                    break
    print(f"best validation loss {best:.6f}; net: {open(os.path.join(args.run, 'net.txt')).read().strip()}")


if __name__ == "__main__":
    main()

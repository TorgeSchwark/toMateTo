#include "policy.h"

#include <algorithm>
#include <cstdio>
#include <cstdlib>

namespace gnn {

namespace {

int distance(const VariantTables& t, int a, int b) {
    return std::max(std::abs(a % t.width - b % t.width), std::abs(a / t.width - b / t.width));
}

int view_square(const VariantTables& t, vmg::Color color, int sq) {
    return color == vmg::WHITE ? sq : (t.height - 1 - sq / t.width) * t.width + sq % t.width;
}

} // namespace

void MoveContext::build(const VariantTables& t, const vmg::Position& p, bool pieces_ready) {
    if (!pieces_ready) pieces.build(t, p);
    attacks.build(t, p, pieces);
    own_king = enemy_king = -1;
    for (int color = 0; color < 2; ++color)
        for (int i = 0; i < pieces.count[static_cast<std::size_t>(color)]; ++i) {
            const int sq = pieces.squares[static_cast<std::size_t>(color)][static_cast<std::size_t>(i)];
            if (!t.v.types[static_cast<std::size_t>(p.cells[static_cast<std::size_t>(sq)].type)].royal) continue;
            (color == p.side ? own_king : enemy_king) = sq;
        }
    const int starting = std::max<int>(1, static_cast<int>(t.v.white_start.size()));
    enemy_share = std::min(1.0f, static_cast<float>(pieces.count[vmg::other(p.side)]) / static_cast<float>(starting));
}

void move_features(const VariantTables& t, const vmg::Position& p, const MoveContext& context, const vmg::Move& move,
                   MoveFeatures& out) {
    const vmg::Cell& mover = p.cells[static_cast<std::size_t>(move.from)];
    const vmg::PieceType& type = t.v.types[static_cast<std::size_t>(mover.type)];
    const vmg::Color us = mover.color, them = vmg::other(us);
    const vmg::Cell nothing{};
    const vmg::Cell& target = move.kind == vmg::Kind::Evolve || move.kind == vmg::Kind::Castle ? nothing : p.cells[static_cast<std::size_t>(move.to)];
    out.type = mover.type;
    out.from_view = view_square(t, us, move.from);
    out.to_view = view_square(t, us, move.to);
    out.moved = (mover.moved && t.moved_matters(mover.type)) ? 1 : 0;
    // eine geschlagene eigene Figur ist kein Beuteschlag
    out.victim = target.empty() || target.color == us ? -1 : target.type;
    if (move.kind == vmg::Kind::EnPassant && p.ep_victim >= 0)
        out.victim = p.cells[static_cast<std::size_t>(p.ep_victim)].type;

    float* m = out.m;
    std::fill_n(m, kMoveDim, 0.0f);
    const int mine = type.royal ? kRoyalValue : t.value[static_cast<std::size_t>(mover.type)];
    const int victim_value = out.victim >= 0 ? t.value[static_cast<std::size_t>(out.victim)] : 0;
    const auto at = [](const auto& per_color, vmg::Color color, int sq) {
        return per_color[color][static_cast<std::size_t>(sq)];
    };
    const bool to_attacked = at(context.attacks.count, them, move.to) > 0;
    const bool to_cheaper = at(context.attacks.cheapest, them, move.to) < mine;
    // Deckt jemand anderes das Zielfeld? Der Ziehende zaehlt nicht mit.
    int defenders = at(context.attacks.count, us, move.to);
    if (defenders > 0 && attacks_square(t.v, p, move.from, move.to, &context.pieces.zones)) --defenders;
    const bool to_defended = defenders > 0;
    const bool to_hanging = to_attacked && !to_defended;
    const bool unsafe = to_cheaper || to_hanging;
    const bool from_attacked = at(context.attacks.count, them, move.from) > 0;
    const bool from_cheaper = at(context.attacks.cheapest, them, move.from) < mine;
    const bool from_hanging = from_attacked && at(context.attacks.count, us, move.from) == 0;

    int i = 0;
    m[i++] = out.victim >= 0 ? 1.0f : 0.0f;                                    // 0
    m[i++] = std::min(3.0f, victim_value / 600.0f);                            // 1
    m[i++] = std::min(3.0f, t.value[static_cast<std::size_t>(mover.type)] / 600.0f); // 2
    m[i++] = to_attacked ? 1.0f : 0.0f;                                        // 3
    m[i++] = to_cheaper ? 1.0f : 0.0f;                                         // 4
    m[i++] = to_defended ? 1.0f : 0.0f;                                        // 5
    m[i++] = to_hanging ? 1.0f : 0.0f;                                         // 6
    m[i++] = from_attacked ? 1.0f : 0.0f;                                      // 7
    m[i++] = from_cheaper ? 1.0f : 0.0f;                                       // 8
    m[i++] = ((from_cheaper || from_hanging) && !unsafe) ? 1.0f : 0.0f;        // 9: bringt sich in Sicherheit

    // Was bedroht die Figur vom Zielfeld aus?
    const int landing = move.promo >= 0 ? move.promo : mover.type;
    const int landing_value = type.royal ? kRoyalValue : t.value[static_cast<std::size_t>(landing)];
    bool check = false, defends_threatened = false;
    int best_target = 0, best_undefended = 0, defended_value = 0;
    for_each_attack(
        t, p, landing, us, move.to, move.from,
        [&](int sq) {
            if (sq == move.from) return;
            const vmg::Cell& c = p.cells[static_cast<std::size_t>(sq)];
            if (c.empty()) return;
            if (c.color == them) {
                if (t.v.types[static_cast<std::size_t>(c.type)].royal) {
                    check = true;
                    return;
                }
                const int value = t.value[static_cast<std::size_t>(c.type)];
                best_target = std::max(best_target, value);
                if (at(context.attacks.count, them, sq) == 0) best_undefended = std::max(best_undefended, value);
            } else if (sq != move.to && at(context.attacks.count, them, sq) > 0) {
                defends_threatened = true;
                if (!t.v.types[static_cast<std::size_t>(c.type)].royal)
                    defended_value = std::max(defended_value, t.value[static_cast<std::size_t>(c.type)]);
            }
        },
        &context.pieces.zones);
    m[i++] = check ? 1.0f : 0.0f;                                              // 10
    m[i++] = (check && !unsafe) ? 1.0f : 0.0f;                                 // 11
    m[i++] = std::min(3.0f, best_target / 600.0f);                             // 12
    m[i++] = (!unsafe && best_target > landing_value) ? 1.0f : 0.0f;           // 13: Gabel/Drohung
    m[i++] = !unsafe ? std::min(3.0f, best_undefended / 600.0f) : 0.0f;        // 14
    m[i++] = defends_threatened ? std::min(3.0f, 0.3f + defended_value / 600.0f) : 0.0f; // 15
    m[i++] = move.promo >= 0
                 ? std::min(3.0f, (t.value[static_cast<std::size_t>(move.promo)] -
                                   t.value[static_cast<std::size_t>(mover.type)]) / 600.0f)
                 : 0.0f;                                                       // 16
    m[i++] = move.kind == vmg::Kind::Castle ? 1.0f : 0.0f;                     // 17
    m[i++] = mover.moved ? 0.0f : 1.0f;                                        // 18: erster Zug dieser Figur
    m[i++] = type.royal ? context.enemy_share : 0.0f;                          // 19: Koenig im Mittelspiel
    m[i++] = type.pawn ? 1.0f : 0.0f;                                          // 20
    const auto approach = [&](int king) {
        if (king < 0) return 0.0f;
        return std::clamp((distance(t, move.from, king) - distance(t, move.to, king)) / 4.0f, -1.5f, 1.5f);
    };
    m[i++] = approach(context.enemy_king);                                     // 21
    m[i++] = type.royal ? 0.0f : approach(context.own_king);                   // 22
    m[i++] = std::clamp((out.to_view / t.width - out.from_view / t.width) / 4.0f, -1.5f, 1.5f); // 23: vorwaerts
    m[i++] = std::clamp((t.square_bonus[static_cast<std::size_t>(mover.type * t.squares + out.to_view)] -
                         t.square_bonus[static_cast<std::size_t>(mover.type * t.squares + out.from_view)]) / 40.0f,
                        -2.0f, 2.0f);                                          // 24
    m[i++] = (out.victim >= 0 && victim_value >= mine) ? 1.0f : 0.0f;          // 25: gewinnender Schlag
    m[i++] = (out.victim >= 0 && !to_defended && !to_attacked) ? 1.0f : 0.0f;  // 26: freie Figur
    m[i++] = (out.victim < 0 && unsafe) ? std::min(3.0f, t.value[static_cast<std::size_t>(mover.type)] / 600.0f)
                                        : 0.0f;                                // 27: Figur einstellen
    static_assert(kMoveDim == 28);
}

template <class R>
bool PolicyModel<R>::save(const std::string& path) {
    const std::string temporary = path + ".tmp";
    std::FILE* f = std::fopen(temporary.c_str(), "wb");
    if (!f) return false;
    const uint32_t header[6] = {0x314C4F50u /* "POL1" */, kTypeDim, kMoveDim, kPolicyEmbed, kPolicyHidden,
                                kPolicySquareHidden};
    bool ok = std::fwrite(header, sizeof(header), 1, f) == 1;
    for (std::vector<R>* p : parameters()) {
        std::vector<float> values(p->begin(), p->end());
        ok = ok && std::fwrite(values.data(), sizeof(float), values.size(), f) == values.size();
    }
    ok = std::fclose(f) == 0 && ok;
    return ok && std::rename(temporary.c_str(), path.c_str()) == 0;
}

template <class R>
bool PolicyModel<R>::load(const std::string& path) {
    create(0);
    std::FILE* f = std::fopen(path.c_str(), "rb");
    if (!f) return false;
    uint32_t header[6];
    bool ok = std::fread(header, sizeof(header), 1, f) == 1 && header[0] == 0x314C4F50u &&
              (header[1] == kTypeDim || header[1] == kTypeDimBase) && header[2] == kMoveDim &&
              header[3] == kPolicyEmbed && header[4] == kPolicyHidden && header[5] == kPolicySquareHidden;
    const bool older = ok && header[1] == kTypeDimBase;
    for (std::vector<R>* p : parameters()) {
        if (older && p == &type1.w) {
            ok = ok && read_widened(f, type1);
            continue;
        }
        std::vector<float> values(p->size());
        ok = ok && std::fread(values.data(), sizeof(float), values.size(), f) == values.size();
        if (ok) std::copy(values.begin(), values.end(), p->begin());
    }
    std::fclose(f);
    return ok;
}

template struct PolicyModel<float>;
template struct PolicyModel<double>;

PolicyTables::PolicyTables(const VariantTables& tables, const PolicyModel<float>& model) : t_(tables), model_(model) {
    const std::size_t rows = static_cast<std::size_t>(t_.types * t_.squares * 2) * kPolicyHidden;
    to_rows_.resize(rows);
    from_rows_.resize(rows);
    capture_rows_.assign(static_cast<std::size_t>(t_.types + 1) * kPolicyHidden, 0.0f);
    float hidden[kPolicyTypeHidden], embed[kPolicyEmbed], x[kPolicySquareIn], extra[kSquareDim];
    float row_hidden[kPolicySquareHidden];
    for (int type = 0; type < t_.types; ++type) {
        model_.type_embedding(t_.type_desc[static_cast<std::size_t>(type)].data(), hidden, embed);
        model_.capture_table.forward(embed, &capture_rows_[static_cast<std::size_t>(type) * kPolicyHidden]);
        std::copy(embed, embed + kPolicyEmbed, x);
        for (int square = 0; square < t_.squares; ++square) {
            for (int moved = 0; moved < 2; ++moved) {
                t_.square_features(type, square, moved != 0, extra);
                std::copy(extra, extra + kSquareDim, x + kPolicyEmbed);
                PolicyModel<float>::square_row_forward(model_.to1, model_.to2, x, row_hidden,
                                                       &to_rows_[square_row(type, square, moved)]);
                PolicyModel<float>::square_row_forward(model_.from1, model_.from2, x, row_hidden,
                                                       &from_rows_[square_row(type, square, moved)]);
            }
        }
    }
    columns_.resize(static_cast<std::size_t>(kMoveDim) * kPolicyHidden);
    for (int i = 0; i < kMoveDim; ++i)
        for (int h = 0; h < kPolicyHidden; ++h)
            columns_[static_cast<std::size_t>(i * kPolicyHidden + h)] =
                model_.dynamic.w[static_cast<std::size_t>(h * kMoveDim + i)];
}

float PolicyTables::score_features(const MoveFeatures& f) const {
    const float* to = &to_rows_[square_row(f.type, f.to_view, f.moved)];
    const float* from = &from_rows_[square_row(f.type, f.from_view, f.moved)];
    const float* capture =
        &capture_rows_[static_cast<std::size_t>(f.victim >= 0 ? f.victim : t_.types) * kPolicyHidden];
    float sum[kPolicyHidden];
    for (int h = 0; h < kPolicyHidden; ++h)
        sum[h] = model_.dynamic.b[static_cast<std::size_t>(h)] + to[h] + from[h] + capture[h];
    float value = model_.linear.b[0] + model_.output.b[0];
    for (int i = 0; i < kMoveDim; ++i) {
        const float m = f.m[i];
        if (m == 0.0f) continue; // die meisten Merkmale sind 0
        const float* column = &columns_[static_cast<std::size_t>(i) * kPolicyHidden];
        for (int h = 0; h < kPolicyHidden; ++h) sum[h] += m * column[h];
        value += m * model_.linear.w[static_cast<std::size_t>(i)];
    }
    for (int h = 0; h < kPolicyHidden; ++h) value += model_.output.w[static_cast<std::size_t>(h)] * std::max(sum[h], 0.0f);
    return value;
}

void PolicyTables::score(const vmg::Position& p, const MoveContext& context, const vmg::Move* moves, int count,
                         float* out) const {
    MoveFeatures features;
    for (int n = 0; n < count; ++n) {
        move_features(t_, p, context, moves[n], features);
        out[n] = score_features(features);
    }
}

} // namespace gnn

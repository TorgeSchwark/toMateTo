// Kleiner Webserver für ToMateTo.
//
// Aufbau: Pro Verbindung wird ein eigener Prozess per fork() gestartet.
// Dadurch teilen sich parallele Spiele keinen Speicher (keine Probleme mit
// globalen Variablen / Transposition-Table in der Engine), und bis zu
// `max_engines` Berechnungen laufen echt parallel auf den 4 Kernen.
// Ein Semaphor (im Shared Memory) begrenzt die gleichzeitigen Suchen.

#include "engine_server.h"


namespace
{

sem_t* engine_slots = nullptr;


// ---------------------------------------------------------------- Helfer

std::string url_decode(const std::string& s)
{
    std::string out;

    for (size_t i = 0; i < s.size(); ++i)
    {
        if (s[i] == '%' && i + 2 < s.size())
        {
            out += static_cast<char>(
                std::strtol(s.substr(i + 1, 2).c_str(), nullptr, 16));
            i += 2;
        }
        else if (s[i] == '+')
            out += ' ';
        else
            out += s[i];
    }

    return out;
}


std::map<std::string, std::string> parse_query(const std::string& q)
{
    std::map<std::string, std::string> result;
    size_t pos = 0;

    while (pos < q.size())
    {
        size_t amp = q.find('&', pos);
        if (amp == std::string::npos)
            amp = q.size();

        std::string pair = q.substr(pos, amp - pos);
        size_t eq = pair.find('=');

        if (eq != std::string::npos)
            result[url_decode(pair.substr(0, eq))] =
                url_decode(pair.substr(eq + 1));

        pos = amp + 1;
    }

    return result;
}


// Sucht einen HTTP-Header (z.B. "authorization:") in den rohen Request-
// Zeilen; gibt dessen Wert zurueck oder "" wenn nicht vorhanden. Nur fuer
// den Admin-Login gebraucht - der Rest des Servers braucht keine Header.
std::string find_header(const std::string& request, const std::string& name)
{
    size_t pos = 0;
    while (pos < request.size())
    {
        size_t line_end = request.find("\r\n", pos);
        if (line_end == std::string::npos)
            break;
        if (line_end == pos)
            break; // Leerzeile = Ende der Header

        const std::string line = request.substr(pos, line_end - pos);
        if (line.size() > name.size())
        {
            bool match = true;
            for (size_t i = 0; i < name.size(); ++i)
                if (std::tolower(static_cast<unsigned char>(line[i])) !=
                    std::tolower(static_cast<unsigned char>(name[i])))
                {
                    match = false;
                    break;
                }
            if (match)
            {
                size_t v = name.size();
                while (v < line.size() && line[v] == ' ')
                    ++v;
                return line.substr(v);
            }
        }
        pos = line_end + 2;
    }
    return "";
}


std::string base64_decode(const std::string& in)
{
    static const std::string chars =
        "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    int table[256];
    for (int& t : table) t = -1;
    for (int i = 0; i < 64; ++i) table[static_cast<unsigned char>(chars[static_cast<size_t>(i)])] = i;

    std::string out;
    int val = 0, bits = -8;
    for (unsigned char c : in)
    {
        if (table[c] == -1)
            break;
        val = (val << 6) + table[c];
        bits += 6;
        if (bits >= 0)
        {
            out += static_cast<char>((val >> bits) & 0xFF);
            bits -= 8;
        }
    }
    return out;
}


// Passwort kommt bewusst aus der Umgebungsvariable, nicht aus dem Quelltext
// (der oeffentlich auf GitHub liegt) - ohne gesetztes Passwort bleibt /admin
// zu (sicher-per-default), nicht offen.
bool admin_authorized(const std::string& auth_header)
{
    const char* expected = std::getenv("TOMATETO_ADMIN_PASSWORD");
    if (!expected || !*expected)
        return false;

    if (auth_header.rfind("Basic ", 0) != 0)
        return false;

    const std::string decoded = base64_decode(auth_header.substr(6));
    const size_t colon = decoded.find(':');
    if (colon == std::string::npos)
        return false;

    return decoded.substr(0, colon) == "admin" && decoded.substr(colon + 1) == expected;
}


std::string html_escape(const std::string& s)
{
    std::string out;
    out.reserve(s.size());
    for (char c : s)
    {
        switch (c)
        {
            case '&': out += "&amp;"; break;
            case '<': out += "&lt;"; break;
            case '>': out += "&gt;"; break;
            case '"': out += "&quot;"; break;
            default:  out += c;
        }
    }
    return out;
}


bool fen_looks_valid(const std::string& fen)
{
    if (fen.empty() || fen.size() > 100)
        return false;

    for (char c : fen)
    {
        bool ok = std::isalnum(static_cast<unsigned char>(c)) ||
                  c == '/' || c == ' ' || c == '-';
        if (!ok)
            return false;
    }

    return true;
}


// ---------------------------------------------------------------- Schach

std::vector<std::string> legal_moves(chess_board& board)
{
    std::vector<std::string> result;

    MoveStacks moves;
    find_all_moves(&moves, &board);

    for (Move* m = moves.capture_moves; m != moves.capture_end; ++m)
        result.push_back(m->move_to_string(board.whites_turn));

    for (Move* m = moves.normal_moves; m != moves.normal_end; ++m)
        result.push_back(m->move_to_string(board.whites_turn));

    return result;
}


bool apply_uci_move(chess_board& board, const std::string& uci)
{
    MoveStacks moves;
    find_all_moves(&moves, &board);

    for (Move* m = moves.capture_moves; m != moves.capture_end; ++m)
    {
        if (m->move_to_string(board.whites_turn) == uci)
        {
            StateInfo st;
            make_move(&board, *m, st);
            return true;
        }
    }

    for (Move* m = moves.normal_moves; m != moves.normal_end; ++m)
    {
        if (m->move_to_string(board.whites_turn) == uci)
        {
            StateInfo st;
            make_move(&board, *m, st);
            return true;
        }
    }

    return false;
}


std::string position_json(chess_board& board, const std::string& prefix)
{
    std::vector<std::string> legal = legal_moves(board);
    bool check = is_in_check(&board);

    std::string status = "ongoing";
    if (legal.empty())
        status = check ? "checkmate" : "stalemate";

    std::string fen = board_to_fen(board);

    std::ostringstream json;
    json << "{" << prefix
         << "\"fen\":\"" << fen << "\","
         << "\"turn\":\"" << (board.whites_turn ? "w" : "b") << "\","
         << "\"check\":" << (check ? "true" : "false") << ","
         << "\"status\":\"" << status << "\","
         << "\"legal\":[";

    for (size_t i = 0; i < legal.size(); ++i)
    {
        if (i)
            json << ",";
        json << "\"" << legal[i] << "\"";
    }

    json << "]}";
    return json.str();
}


std::string error_json(const std::string& msg)
{
    return "{\"error\":\"" + msg + "\"}";
}


// ---------------------------------------------------------------- Spiel-Log
//
// Ein Spieler pro fork()ter Kindprozess, ohne gemeinsamen Speicher - eine
// Datenbank-Engine waere hier reiner Overhead. Stattdessen: eine simple
// Append-only-CSV-Datei, wie training_results.csv/strength_results.csv es in
// nnue-chess schon vormachen. Jede Zeile ist EIN write()-Syscall mit
// O_APPEND: auf Linux ist das fuer Schreiblaengen bis PIPE_BUF (>=4096 Byte,
// eine Partie-Zeile bleibt weit darunter) atomar, auch wenn mehrere
// Kindprozesse gleichzeitig anhaengen - kein Lock noetig.

std::string csv_field(std::string s, std::size_t max_len)
{
    // Kommas/Anfuehrungszeichen/Zeilenumbrueche wuerden die Spaltenstruktur
    // zerstoeren; alles andere (auch UTF-8-Spitznamen) bleibt erhalten.
    std::string out;
    for (char c : s)
    {
        if (c == ',' || c == '"' || c == '\n' || c == '\r')
            continue;
        out += c;
        if (out.size() >= max_len)
            break;
    }
    return out;
}


bool append_game_log(const std::string& web_dir,
                     const std::string& nickname,
                     const std::string& player_color,
                     const std::string& result,
                     const std::string& reason,
                     const std::string& moves,
                     const std::string& final_fen)
{
    const std::string path = web_dir + "/games.csv";

    // O_CREAT|O_EXCL: hoechstens EIN gleichzeitig fork()ter Kindprozess kann
    // diese Datei je anlegen (Kernel garantiert das atomar) - der schreibt
    // die Kopfzeile, alle anderen bekommen EEXIST und ueberspringen sie.
    // Kein Lock, keine Race-Duplikat-Kopfzeile, selbst wenn die allerersten
    // Anfragen der Datei gleichzeitig eintreffen.
    int create_fd = open(path.c_str(), O_WRONLY | O_CREAT | O_EXCL, 0644);
    if (create_fd >= 0)
    {
        static const char header[] =
            "timestamp,nickname,player_color,result,reason,moves,final_fen\n";
        ssize_t written = write(create_fd, header, sizeof(header) - 1);
        (void)written; // best-effort - a torn header line still leaves later game rows intact
        close(create_fd);
    }

    int fd = open(path.c_str(), O_WRONLY | O_APPEND);
    if (fd < 0)
        return false;

    std::ostringstream line;
    line << std::time(nullptr) << ","
         << csv_field(nickname, 64) << ","
         << csv_field(player_color, 8) << ","
         << csv_field(result, 8) << ","
         << csv_field(reason, 32) << ","
         << csv_field(moves, 4000) << ","
         << csv_field(final_fen, 100) << "\n";

    const std::string data = line.str();
    size_t sent = 0;
    while (sent < data.size())
    {
        ssize_t n = write(fd, data.data() + sent, data.size() - sent);
        if (n <= 0)
            break;
        sent += static_cast<size_t>(n);
    }

    close(fd);
    return true;
}


// ---------------------------------------------------------------- Admin-Seite

struct GameRow
{
    std::time_t timestamp = 0;
    std::string nickname, player_color, result, reason, moves, final_fen;
};

// Trennen reicht (kein Quoting/Escaping noetig): append_game_log() filtert
// Kommas schon beim Schreiben aus jedem Feld heraus (siehe csv_field()), ein
// Feld kann also nie selbst ein Komma enthalten.
std::vector<std::string> split_csv_line(const std::string& line)
{
    std::vector<std::string> out;
    size_t start = 0;
    for (size_t i = 0; i <= line.size(); ++i)
    {
        if (i == line.size() || line[i] == ',')
        {
            out.push_back(line.substr(start, i - start));
            start = i + 1;
        }
    }
    return out;
}


std::vector<GameRow> load_games(const std::string& web_dir)
{
    std::vector<GameRow> rows;
    std::ifstream file(web_dir + "/games.csv");
    if (!file)
        return rows;

    std::string line;
    std::getline(file, line); // Kopfzeile ueberspringen
    while (std::getline(file, line))
    {
        if (line.empty())
            continue;
        auto f = split_csv_line(line);
        if (f.size() < 7)
            continue; // unvollstaendige/kaputte Zeile - ueberspringen statt abzustuerzen

        GameRow g;
        try { g.timestamp = static_cast<std::time_t>(std::stoll(f[0])); } catch (...) { continue; }
        g.nickname = f[1];
        g.player_color = f[2];
        g.result = f[3];
        g.reason = f[4];
        g.moves = f[5];
        g.final_fen = f[6];
        rows.push_back(std::move(g));
    }
    return rows;
}


std::string format_timestamp(std::time_t t)
{
    char buf[32];
    std::tm tmv{};
    localtime_r(&t, &tmv);
    std::strftime(buf, sizeof(buf), "%Y-%m-%d %H:%M:%S", &tmv);
    return buf;
}


std::string render_admin_page(const std::string& web_dir)
{
    std::vector<GameRow> rows = load_games(web_dir);
    // Neueste zuerst.
    std::sort(rows.begin(), rows.end(),
             [](const GameRow& a, const GameRow& b) { return a.timestamp > b.timestamp; });

    // Zusammenfassung pro Spitzname.
    struct Stats { int games = 0, wins = 0, losses = 0, draws = 0; };
    std::map<std::string, Stats> by_name;
    for (const GameRow& g : rows)
    {
        Stats& s = by_name[g.nickname];
        s.games++;
        if (g.result == "win") s.wins++;
        else if (g.result == "loss") s.losses++;
        else s.draws++;
    }

    std::ostringstream html;
    html << "<!DOCTYPE html><html lang=\"de\"><head><meta charset=\"utf-8\">"
         << "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
         << "<title>ToMateTo Admin</title><style>"
         << "body{font-family:system-ui,sans-serif;background:#10141a;color:#e4e8ef;padding:20px;max-width:1100px;"
         << "margin:0 auto}h1,h2{color:#fff}table{width:100%;border-collapse:collapse;font-size:14px;margin-bottom:32px}"
         << "th,td{text-align:left;padding:6px 10px;border-bottom:1px solid #2a3341}"
         << "th{color:#8a97a8;text-transform:uppercase;font-size:11px}"
         << "tr:hover{background:rgba(255,255,255,.04)}.win{color:#3ecf8e}.loss{color:#ef5b5b}.draw{color:#e8b339}"
         << "details{max-width:360px}summary{cursor:pointer;color:#4f8cff}"
         << "code{word-break:break-all;font-size:12px;color:#8a97a8}"
         << "</style></head><body>";

    html << "<h1>ToMateTo - Spiele-Log</h1>"
         << "<p>" << rows.size() << " Partien insgesamt, " << by_name.size() << " unterschiedliche Spitznamen.</p>";

    html << "<h2>Nach Spitzname</h2><table><thead><tr>"
         << "<th>Spitzname</th><th>Partien</th><th>Siege</th><th>Niederlagen</th><th>Remis</th><th>Sieg-%</th>"
         << "</tr></thead><tbody>";
    for (const auto& [name, s] : by_name)
    {
        const double pct = s.games ? 100.0 * s.wins / s.games : 0.0;
        html << "<tr><td>" << html_escape(name) << "</td><td>" << s.games << "</td>"
             << "<td class=\"win\">" << s.wins << "</td><td class=\"loss\">" << s.losses << "</td>"
             << "<td class=\"draw\">" << s.draws << "</td><td>" << std::fixed << std::setprecision(1) << pct
             << "%</td></tr>";
    }
    html << "</tbody></table>";

    html << "<h2>Alle Partien</h2><table><thead><tr>"
         << "<th>Zeit</th><th>Spitzname</th><th>Farbe</th><th>Ergebnis</th><th>Grund</th>"
         << "<th>Zuege</th><th>Endstellung</th></tr></thead><tbody>";
    for (const GameRow& g : rows)
    {
        html << "<tr><td>" << format_timestamp(g.timestamp) << "</td>"
             << "<td>" << html_escape(g.nickname) << "</td>"
             << "<td>" << html_escape(g.player_color) << "</td>"
             << "<td class=\"" << html_escape(g.result) << "\">" << html_escape(g.result) << "</td>"
             << "<td>" << html_escape(g.reason) << "</td>"
             << "<td><details><summary>anzeigen</summary><code>" << html_escape(g.moves) << "</code></details></td>"
             << "<td><code>" << html_escape(g.final_fen) << "</code></td></tr>";
    }
    html << "</tbody></table></body></html>";
    return html.str();
}


// ---------------------------------------------------------------- API

std::string handle_api(const std::string& route,
                       const std::map<std::string, std::string>& q,
                       const std::string& web_dir)
{
    auto fen_it = q.find("fen");

    if (fen_it == q.end() || !fen_looks_valid(fen_it->second))
        return error_json("invalid fen");

    const std::string& fen = fen_it->second;

    chess_board board;
    setup_fen_position(board, fen);

    if (route == "/api/info")
        return position_json(board, "");

    if (route == "/api/move")
    {
        auto mv = q.find("move");

        if (mv == q.end() || !apply_uci_move(board, mv->second))
            return error_json("illegal move");

        return position_json(board, "\"move\":\"" + mv->second + "\",");
    }

    if (route == "/api/engine")
    {
        double seconds = 2.0;

        auto t = q.find("time");
        if (t != q.end())
            seconds = std::atof(t->second.c_str());

        if (seconds < 0.1)
            seconds = 0.1;
        if (seconds > 30.0)
            seconds = 30.0;

        if (legal_moves(board).empty())
            return error_json("game over");

        while (sem_wait(engine_slots) == -1 && errno == EINTR)
        {
        }

        Profiler::reset();
        std::string move = alpha_beta_tt_toMateTo(fen, seconds);
        Profiler::print();

        sem_post(engine_slots);

        if (move.empty() || !apply_uci_move(board, move))
            return error_json("engine returned no legal move");

        return position_json(board, "\"move\":\"" + move + "\",");
    }

    if (route == "/api/log_game")
    {
        // fen (schon oben validiert) = Endstellung. nickname/result/reason
        // sind Pflicht, moves optional (leere Partie waere sinnlos, aber
        // kein Absturzgrund).
        auto name_it = q.find("nickname");
        auto color_it = q.find("player_color");
        auto result_it = q.find("result");
        auto reason_it = q.find("reason");
        auto moves_it = q.find("moves");

        if (name_it == q.end() || name_it->second.empty())
            return error_json("missing nickname");
        if (result_it == q.end() ||
            (result_it->second != "win" && result_it->second != "loss" &&
             result_it->second != "draw"))
            return error_json("invalid result");

        const std::string player_color =
            (color_it != q.end() && (color_it->second == "w" || color_it->second == "b"))
                ? color_it->second : "?";
        const std::string reason = reason_it != q.end() ? reason_it->second : "";
        const std::string moves = moves_it != q.end() ? moves_it->second : "";

        if (!append_game_log(web_dir, name_it->second, player_color, result_it->second,
                             reason, moves, fen))
            return error_json("could not write game log");

        return "{\"ok\":true}";
    }

    return error_json("unknown route");
}


// ---------------------------------------------------------------- HTTP

void send_response(int fd,
                   int status,
                   const std::string& type,
                   const std::string& body)
{
    const char* text = status == 200 ? "OK"
                     : status == 404 ? "Not Found"
                                     : "Bad Request";

    std::ostringstream head;
    head << "HTTP/1.1 " << status << " " << text << "\r\n"
         << "Content-Type: " << type << "\r\n"
         << "Content-Length: " << body.size() << "\r\n"
         << "Cache-Control: no-store\r\n"
         << "Connection: close\r\n\r\n";

    std::string data = head.str() + body;

    size_t sent = 0;
    while (sent < data.size())
    {
        ssize_t n = write(fd, data.data() + sent, data.size() - sent);
        if (n <= 0)
            break;
        sent += static_cast<size_t>(n);
    }
}


void send_unauthorized(int fd)
{
    static const std::string body = "Anmeldung erforderlich.";

    std::ostringstream head;
    head << "HTTP/1.1 401 Unauthorized\r\n"
         << "WWW-Authenticate: Basic realm=\"ToMateTo Admin\"\r\n"
         << "Content-Type: text/plain; charset=utf-8\r\n"
         << "Content-Length: " << body.size() << "\r\n"
         << "Cache-Control: no-store\r\n"
         << "Connection: close\r\n\r\n";

    std::string data = head.str() + body;
    size_t sent = 0;
    while (sent < data.size())
    {
        ssize_t n = write(fd, data.data() + sent, data.size() - sent);
        if (n <= 0)
            break;
        sent += static_cast<size_t>(n);
    }
}


void handle_client(int fd, const std::string& web_dir)
{
    std::string request;
    char buf[2048];

    while (request.find("\r\n\r\n") == std::string::npos &&
           request.size() < 16384)
    {
        ssize_t n = read(fd, buf, sizeof(buf));
        if (n <= 0)
            return;
        request.append(buf, static_cast<size_t>(n));
    }

    std::istringstream line(request.substr(0, request.find("\r\n")));
    std::string method, target, version;
    line >> method >> target >> version;

    if (method != "GET")
    {
        send_response(fd, 400, "text/plain", "only GET supported");
        return;
    }

    std::string route = target;
    std::string query;

    size_t qm = target.find('?');
    if (qm != std::string::npos)
    {
        route = target.substr(0, qm);
        query = target.substr(qm + 1);
    }

    if (route == "/" || route == "/index.html")
    {
        std::ifstream file(web_dir + "/index.html", std::ios::binary);

        if (!file)
        {
            send_response(fd, 404, "text/plain",
                          "index.html not found in " + web_dir);
            return;
        }

        std::stringstream content;
        content << file.rdbuf();
        send_response(fd, 200, "text/html; charset=utf-8", content.str());
        return;
    }

    if (route == "/admin")
    {
        // Passwortgeschuetzt via HTTP Basic Auth (siehe admin_authorized()) -
        // ohne gesetztes TOMATETO_ADMIN_PASSWORD bleibt die Seite zu, egal
        // was im Authorization-Header steht.
        if (!admin_authorized(find_header(request, "authorization:")))
        {
            send_unauthorized(fd);
            return;
        }
        send_response(fd, 200, "text/html; charset=utf-8", render_admin_page(web_dir));
        return;
    }

    if (route.rfind("/api/", 0) == 0)
    {
        send_response(fd, 200, "application/json",
                      handle_api(route, parse_query(query), web_dir));
        return;
    }

    send_response(fd, 404, "text/plain", "not found");
}

}


// ---------------------------------------------------------------- Start

void run_web_server(int port, const std::string& web_dir, int max_engines)
{
    signal(SIGCHLD, SIG_IGN);
    signal(SIGPIPE, SIG_IGN);

    engine_slots = static_cast<sem_t*>(
        mmap(nullptr, sizeof(sem_t), PROT_READ | PROT_WRITE,
             MAP_SHARED | MAP_ANONYMOUS, -1, 0));

    if (engine_slots == MAP_FAILED ||
        sem_init(engine_slots, 1, static_cast<unsigned>(max_engines)) != 0)
        throw std::runtime_error("semaphore init failed");

    int server = socket(AF_INET, SOCK_STREAM, 0);
    if (server < 0)
        throw std::runtime_error("socket failed");

    int yes = 1;
    setsockopt(server, SOL_SOCKET, SO_REUSEADDR, &yes, sizeof(yes));

    sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_ANY);
    addr.sin_port = htons(static_cast<uint16_t>(port));

    if (bind(server, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) < 0)
        throw std::runtime_error("bind failed (Port belegt?)");

    if (listen(server, 32) < 0)
        throw std::runtime_error("listen failed");

    std::cout << "ToMateTo laeuft auf http://0.0.0.0:" << port
              << "  (" << max_engines << " Engine-Slots)\n";

    while (true)
    {
        int client = accept(server, nullptr, nullptr);

        if (client < 0)
        {
            if (errno == EINTR)
                continue;
            break;
        }

        pid_t pid = fork();

        if (pid == 0)
        {
            close(server);
            alarm(120);
            handle_client(client, web_dir);
            close(client);
            _exit(0);
        }

        close(client);
    }

    close(server);
}

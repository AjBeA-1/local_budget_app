"""Outil interactif (consultation). Utilise app.py sans le modifier.

Lancement : python3 outil_interactif.py [dossier_des_csv]
"""

import html
import re
import sys
import webbrowser
from collections import defaultdict
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import app

MONTHS = ("janvier février mars avril mai juin juillet août "
          "septembre octobre novembre décembre").split()
GROUPS = (("obligatoire", "Obligatoire", "#d85a30"),
          ("preferable", "Préférable", "#7f77dd"),
          ("plaisir", "Plaisir", "#1d9e75"))
SAVINGS = {name for name, _ in app.SAVING_POSTS}


def load_data(directory: Path):
    """Même lecture que BudgetApp.analyze(), sans la fenêtre (à tenir à jour)."""
    _, sources, _, _ = app.read_csv_directory(directory)
    learning = app.load_learning()
    parsed = []
    for index, source in enumerate(sources, start=1):
        date = app.parse_date(source.get("__date", ""))
        amount = app.parse_amount(source.get("__amount", ""))
        if date is None or amount is None:
            continue
        label = source.get("__label") or f"Opération {index}"
        parsed.append({
            "date": date, "amount": amount, "label": label,
            "category": app.categorize(label, source.get("__category", ""),
                                       learning, amount, date),
            "account": source.get("__account", "?"),
            "space": source.get("__space", ""),
            "type": source.get("Type", ""),
            "balance": app.parse_amount(source.get("Solde (2)", "")),
            "internal": bool(source.get("__internal")),
            "reason": "automatique (N26)" if source.get("__internal") else "",
        })
    if not parsed:
        raise ValueError(f"Aucune opération lisible dans {directory}")
    app.mark_account_transfers(parsed)
    app.apply_internal_choices(parsed, app.read_learning_file())
    settings = app.normalize_period_trigger_settings(learning.get("period_trigger_settings"))
    periods = app.assign_periods(parsed, settings)
    for period in periods:
        for row in parsed:
            if row.get("period") == period["key"]:
                row["period_start"], row["period_end"] = period["start"], period["end"]
    return parsed, learning


def item_of(row, items, hierarchy):
    """Poste d'une opération, mêmes règles que le Tableau de bord."""
    category, chain = row["category"], []
    while category and category.casefold() not in chain:
        chain.append(category.casefold())
        category = hierarchy.get(category)
    found = next((i for level in chain for i, item in enumerate(items)
                  if level in [c.casefold() for c in item["categories"]]), None)
    if found is None:
        found = next((i for i, item in enumerate(items) if item["motif"]
                      and re.search(item["motif"], row["label"], re.IGNORECASE)), None)
    if row["internal"]:
        found = next((i for i, item in enumerate(items) if item["section"] == "regulier" and (
            i == found or re.search(r"(?<!\w)" + re.escape(item["nom"]) + r"(?!\w)",
                                    row["label"], re.IGNORECASE))), None)
    return found


def summarize(rows, items, hierarchy, budgets):
    """Chiffres de chaque mois, du plus ancien au plus récent."""
    wanted = {name.casefold(): value for name, value in budgets.items()}
    limits = [next((wanted[c.casefold()] for c in item["categories"]
                    if c.casefold() in wanted), 0) for item in items]
    months = {}
    for row in sorted(rows, key=lambda r: r["date"]):
        if not row.get("period"):
            continue
        reference = row["period_start"] + timedelta(days=15)
        month = months.setdefault(row["period"], {
            "year": reference.year, "month": reference.month, "income": 0, "unknown": 0,
            "ops": defaultdict(list), "other": [], "count": 1,
            "key": row["period"], "incomes": [], "refunds": []})
        if not row["internal"]:
            month["unknown"] += row["category"] == app.UNKNOWN_CATEGORY
            if row["amount"] > 0 and app.root_category(row["category"], hierarchy) == "Revenus":
                month["income"] += row["amount"]
                month["incomes"].append(row)
            elif row["amount"] > 0:
                month["refunds"].append(row)
        if row["amount"] < 0:
            index = item_of(row, items, hierarchy)
            if index is not None:
                month["ops"][index].append(row)
            elif not row["internal"]:
                month["other"].append(row)
    result = [months[key] for key in sorted(months)]
    for month in result:
        paid = {i: -sum(r["amount"] for r in ops) for i, ops in month["ops"].items()}
        month["saved"] = sum(v for i, v in paid.items() if items[i]["nom"] in SAVINGS)
        month["spent"] = sum(paid.values()) - month["saved"] - sum(r["amount"] for r in month["other"])
    return result, limits


def merge(months):
    """Cumul de plusieurs mois pour la vue annuelle."""
    total = {key: sum(m[key] for m in months)
             for key in ("income", "unknown", "saved", "spent", "count")}
    total["ops"], total["other"] = defaultdict(list), []
    total["key"] = months[-1]["key"]
    total["incomes"] = [r for m in months for r in m["incomes"]]
    total["refunds"] = [r for m in months for r in m["refunds"]]
    for month in months:
        for index, ops in month["ops"].items():
            total["ops"][index] += ops
        total["other"] += month["other"]
    return total


def operations_html(rows):
    return "".join(
        f'<div class="line op"><span>{r["date"]:%d/%m} · {html.escape(app.tag(r) + r["label"])}</span>'
        f'<span>{app.euro(-r["amount"])}</span></div>' for r in rows)


def chart_html(year_months):
    """Courbes revenus / dépensé des mois d'une année."""
    top = max((max(m["income"], m["spent"]) for m in year_months), default=0) or 1
    lines, labels = "", ""
    for key, color in (("income", "#1d9e75"), ("spent", "#d85a30")):
        points = [(20 + (m["month"] - 1) * 24, 90 - m[key] / top * 80) for m in year_months]
        lines += (f'<polyline fill="none" stroke="{color}" stroke-width="2" points="'
                  + " ".join(f"{x},{y:.0f}" for x, y in points) + '"/>')
        lines += "".join(f'<circle cx="{x}" cy="{y:.0f}" r="3" fill="{color}"><title>'
                         f'{app.euro(m[key])}</title></circle>'
                         for (x, y), m in zip(points, year_months))
    for number, name in enumerate(MONTHS):
        labels += f'<text x="{20 + number * 24}" y="106">{name[0].upper()}</text>'
    return f'<svg viewBox="0 0 308 110">{lines}{labels}</svg><small>Vert : revenus. Orange : dépensé.</small>'


def view_html(data, items, limits, year_months, current):
    paid = {i: -sum(r["amount"] for r in ops) for i, ops in data["ops"].items()}
    groups, bars, alerts, waiting = "", "", [], 0
    totals = {g: (sum(v for i, v in paid.items() if items[i]["groupe"] == g),
                  sum(limits[i] for i, item in enumerate(items) if item["groupe"] == g) * data["count"])
              for g, _, _ in GROUPS}
    top = max(max(values) for values in totals.values()) or 1
    for position, (group, title, color) in enumerate(GROUPS):
        used, budget = totals[group]
        if budget:
            note = (f"reste {app.euro(budget - used)}" if used <= budget
                    else f"dépassé de {app.euro(used - budget)}") + f" sur {app.euro(budget)}"
        else:
            note = "budget à définir"
        detail = ""
        for index, item in enumerate(items):
            if item["groupe"] != group:
                continue
            limit = limits[index] * data["count"]
            value = paid.get(index, 0)
            if limit and value > limit + 0.005:
                alerts.append(f'⚠ {item["nom"]} : {app.euro(value - limit)} au-dessus du prévu')
            if item["section"] == "regulier" and not value:
                waiting += 1
            if value:
                detail += (f'<div class="line head"><span>{html.escape(item["nom"])}</span>'
                           f'<span>{app.euro(value)}</span></div>' + operations_html(data["ops"][index]))
        width = min(used / budget, 1) * 100 if budget else 0
        groups += (f'<section><span style="color:{color}">●</span> {title}<b>{app.euro(used)}</b>'
                   f'<div class="track"><i style="width:{width:.0f}%;background:{color}"></i></div>'
                   f'<small>{note}</small><details><summary>Détail</summary>'
                   f'{detail or "<p>Aucune opération.</p>"}</details></section>')
        for offset, value, opacity in ((0, budget, .35), (26, used, 1)):
            height = value / top * 84
            bars += (f'<rect x="{20 + position * 78 + offset}" y="{92 - height:.0f}" width="24" '
                     f'height="{height:.0f}" fill="{color}" opacity="{opacity}">'
                     f'<title>{app.euro(value)}</title></rect>')
        bars += f'<text x="{45 + position * 78}" y="108">{title}</text>'
    obligatory = totals["obligatoire"][0]
    if current and waiting:
        alerts.append(f"○ {waiting} paiements réguliers encore attendus")
    if data["unknown"]:
        alerts.append(f'? {data["unknown"]} opérations non classées')
    other = ""
    if data["other"]:
        total = -sum(r["amount"] for r in data["other"])
        other = (f'<section><details><summary>Dépenses hors postes : {app.euro(total)}</summary>'
                 f'{operations_html(data["other"])}</details></section>')
    kpis = "".join(
        f'<section>{title}<b>{app.euro(value)}</b><small>{note}</small></section>'
        for title, value, note in (
            ("Revenus", data["income"], ""), ("Dépensé", data["spent"], "hors épargne"),
            ("Reste à vivre", data["income"] - obligatory, "après l’obligatoire"),
            ("Mis de côté", data["saved"], "")))
    return (f'<div class="g4">{kpis}</div><div class="g3">{groups}</div><div class="g2">'
            f'<section>Prévu / réel<svg viewBox="0 0 260 112">{bars}</svg>'
            '<small>Clair : prévu. Plein : réel.</small></section>'
            f'<section>Évolution sur l’année{chart_html(year_months)}</section></div>'
            f'<section>À retenir{"".join(f"<p>{html.escape(a)}</p>" for a in alerts) or "<p>Rien à signaler.</p>"}'
            f'</section>{other}')


def line_html(name, value, extra="", css="line"):
    return f'<div class="{css}"><span>{name}</span><span>{value}{extra}</span></div>'


def income_html(data, year_months):
    """Revenus de la période, par source, et mois par mois sur l'année."""
    sources = defaultdict(float)
    for row in data["incomes"]:
        sources[app.tag(row) + row["label"]] += row["amount"]
    listed = "".join(
        line_html(html.escape(name), app.euro(value), f' · {value / data["income"] * 100:.0f} %')
        for name, value in sorted(sources.items(), key=lambda s: -s[1]))
    total = sum(m["income"] for m in year_months)
    history = "".join(line_html(f'{MONTHS[m["month"] - 1]} {m["year"]}', app.euro(m["income"]))
                      for m in year_months)
    others = "".join(line_html(f'{r["date"]:%d/%m} · {html.escape(app.tag(r) + r["label"])}',
                               app.euro(r["amount"]), css="line op") for r in data["refunds"])
    return (f'<div class="g4"><section>Revenus de la période<b>{app.euro(data["income"])}</b></section>'
            f'<section>Moyenne mensuelle<b>{app.euro(total / len(year_months))}</b></section>'
            f'<section>Total importé sur l’année<b>{app.euro(total)}</b></section></div>'
            f'<section>Par source{listed or "<p>Aucune opération en catégorie Revenus.</p>"}</section>'
            f'<section>Mois par mois{history}</section>'
            '<section><details><summary>Autres entrées non comptées en revenus</summary>'
            f'{others or "<p>Aucune.</p>"}</details></section>')


def type_html(items, limits, budgets, hierarchy, average):
    """Budget type : montant prévu par poste, par mois et par an."""
    result = ""
    for group, title, color in GROUPS:
        lines, total = "", 0
        for index, item in enumerate(items):
            if item["groupe"] != group:
                continue
            limit = limits[index]
            total += limit
            share = f" · {limit / average * 100:.0f} %" if average and limit else ""
            value = f"{app.euro(limit)} / mois · {app.euro(limit * 12)} / an" if limit else "à définir"
            lines += line_html(html.escape(item["nom"]), value, share)
            wanted = {c.casefold() for c in item["categories"]}
            for name, amount in sorted(budgets.items()):
                parent = hierarchy.get(name)
                if parent and parent.casefold() in wanted and name.casefold() not in wanted:
                    lines += line_html("↳ " + html.escape(name), f"{app.euro(amount)} / mois",
                                       css="line op")
        result += (f'<section><span style="color:{color}">●</span> {title}'
                   f'<b>{app.euro(total)} / mois</b>{lines}</section>')
    return ('<p>Tes budgets actuels. Le pourcentage est calculé sur le revenu mensuel moyen.</p>'
            + result)


def month_budget_html(data, items, limits):
    """Prévu / réel de chaque poste, avec recherche et filtre."""
    cards = ""
    for group, title, color in GROUPS:
        for index, item in enumerate(items):
            if item["groupe"] != group:
                continue
            ops = data["ops"].get(index, [])
            used = -sum(r["amount"] for r in ops)
            limit = limits[index] * data["count"]
            if not limit and not used:
                continue
            if not limit:
                note = "Pas de budget défini"
            elif used > limit + 0.005:
                note = f"⚠ Au-dessus du prévu de {app.euro(used - limit)}"
            else:
                note = f"Reste {app.euro(limit - used)}"
            width = min(used / limit, 1) * 100 if limit else 0
            search = " ".join([item["nom"], *(r["label"] for r in ops)]).casefold()
            cards += (f'<section class="post" data-group="{group}" data-search="{html.escape(search)}">'
                      f'<span style="color:{color}">●</span> {html.escape(item["nom"])}'
                      f'<b>{app.euro(used)}</b><small>Prévu : {app.euro(limit) if limit else "—"}</small>'
                      f'<div class="track"><i style="width:{width:.0f}%;background:{color}"></i></div>'
                      f'<small>{note}</small><details><summary>{len(ops)} opération(s)</summary>'
                      f'{operations_html(ops)}</details></section>')
    options = "".join(f'<option value="{g}">{t}</option>' for g, t, _ in GROUPS)
    return ('<div class="bar"><input type="search" placeholder="Rechercher une dépense">'
            f'<select class="filter"><option value="">Tous les groupes</option>{options}</select></div>'
            f'<div class="g3">{cards}</div>')


def savings_html(balances, obligatory):
    """Provisions, enveloppes et épargne à la fin de la période."""
    if balances is None:
        return "<section><p>Non disponible : cette période précède tes montants de départ.</p></section>"
    result = ""
    precaution = sum(p["reste"] for p in balances["posts"]
                     if p["compte"] == "Épargne" and p["nom"] == "Epargne de précaution")
    if obligatory > 0:
        result += (f'<section>Épargne de précaution<b>{app.euro(precaution)}</b><small>Environ '
                   f'{precaution / obligatory:.1f} mois de dépenses obligatoires</small></section>')
    for account, title in (("PR", "Provisions PR"), ("N26", "Enveloppes N26"), ("Épargne", "Épargne")):
        posts = [p for p in balances["posts"] if p["compte"] == account]
        lines = "".join(
            line_html(html.escape(p["nom"]), app.euro(p["reste"]))
            + f'<small>entré {app.euro(p["entre"])} · dépensé {app.euro(p["paye"])}</small>'
            for p in posts)
        if posts:
            result += (f'<section>{title}<b>{app.euro(sum(p["reste"] for p in posts))}</b>'
                       f'{lines}</section>')
    return result


STYLE = """:root{color-scheme:light dark;--bg:#f0eee6;--card:#faf9f5;--text:#3d3929;--soft:#73705f;--line:#e3dfd3}
@media (prefers-color-scheme:dark){:root{--bg:#262624;--card:#30302e;--text:#f0eee6;--soft:#b0ada0;--line:#46453f}}
body{margin:0 auto;max-width:1000px;padding:16px;display:flex;gap:12px;align-items:flex-start;background:var(--bg);color:var(--text);font:14px system-ui,sans-serif}
nav{width:140px;flex:none}main{flex:1;min-width:0}
nav,section{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px}
nav .menu{display:block;width:100%;text-align:left;border:0;border-radius:8px;cursor:pointer}
input{font:inherit;color:var(--text);background:var(--card);border:1px solid var(--line);border-radius:16px;padding:5px 12px}
section{margin-bottom:10px}b{display:block;font-size:20px}small,p{color:var(--soft)}p{margin:4px 0}
.g4,.g3,.g2{display:grid;gap:10px}.g4{grid-template-columns:repeat(auto-fit,minmax(140px,1fr))}
.g3{grid-template-columns:repeat(auto-fit,minmax(200px,1fr));align-items:start}.g2{grid-template-columns:repeat(auto-fit,minmax(280px,1fr))}
.track{height:8px;border-radius:4px;background:var(--line);margin:6px 0}.track i{display:block;height:8px;border-radius:4px}
svg{display:block;width:100%}text{font-size:11px;fill:var(--soft);text-anchor:middle}
summary{cursor:pointer;color:var(--soft);font-size:12px}
.line{display:flex;justify-content:space-between;gap:8px;overflow-wrap:anywhere}.head{font-weight:600;margin-top:8px}.op{font-size:12px;color:var(--soft)}
.bar{display:flex;gap:6px;margin-bottom:10px}button,select{font:inherit;color:var(--text);background:var(--card);border:1px solid var(--line);border-radius:16px;padding:5px 12px}
button[aria-pressed=true]{background:var(--text);color:var(--card)}
@media (max-width:700px){body{display:block}nav{width:auto;margin-bottom:10px}}"""

SCRIPT = """var mode='m',page='0';
function all(q){return document.querySelectorAll(q)}
function show(){var s=document.getElementById(mode);
all('.bar > select[id]').forEach(function(x){x.hidden=x!==s});
all('.view').forEach(function(v){v.hidden=v.id!==s.value});
all('[data-page]').forEach(function(p){p.hidden=p.dataset.page!==page});
all('[data-go]').forEach(function(b){b.setAttribute('aria-pressed',b.dataset.go===page)});
all('[data-mode]').forEach(function(b){b.setAttribute('aria-pressed',b.dataset.mode===mode)})}
all('[data-go]').forEach(function(b){b.onclick=function(){page=b.dataset.go;show()}});
all('[data-mode]').forEach(function(b){b.onclick=function(){mode=b.dataset.mode;show()}});
all('[data-step]').forEach(function(b){b.onclick=function(){var s=document.getElementById(mode);
var i=s.selectedIndex+Number(b.dataset.step);if(i>=0&&i<s.options.length){s.selectedIndex=i;show()}}});
all('.bar > select[id]').forEach(function(s){s.onchange=show});
all('input[type=search], select.filter').forEach(function(field){field.oninput=function(){
var box=field.closest('[data-page]'),text=box.querySelector('input').value.toLowerCase(),
group=box.querySelector('select').value;
box.querySelectorAll('.post').forEach(function(p){
p.hidden=!(p.dataset.search.includes(text)&&(!group||p.dataset.group===group))})}});show()"""


def build_page(directory: Path) -> str:
    rows, learning = load_data(directory)
    items = app.load_dashboard_config()
    hierarchy = learning.get("category_hierarchy", {})
    months, limits = summarize(rows, items, hierarchy, learning.get("categories_budgets", {}))
    budgets = learning.get("categories_budgets", {})
    config = app.load_balance_config(months[-1]["key"])
    first_start = min((p["date"] for p in config["postes"]), default="")
    hidden = set(config.get("masques", []))
    average = sum(m["income"] for m in months) / len(months)
    budget_type = type_html(items, limits, budgets, hierarchy, average)

    def view(identifier, data, year, current):
        start = next(r["period_start"] for r in rows if r.get("period") == data["key"])
        balances = None
        if f"{start:%Y-%m-%d}" >= first_start:
            balances = app.compute_balances(rows, data["key"], config, hierarchy)
            balances["posts"] = [p for p in balances["posts"]
                                 if not (p["compte"] == "N26" and p["nom"] in hidden)]
        obligatory = -sum(r["amount"] for i, ops in data["ops"].items() for r in ops
                          if items[i]["groupe"] == "obligatoire") / data["count"]
        pages = (view_html(data, items, limits, year, current), income_html(data, year),
                 budget_type, month_budget_html(data, items, limits),
                 savings_html(balances, obligatory))
        return f'<div class="view" id="{identifier}">' + "".join(
            f'<div data-page="{n}">{content}</div>' for n, content in enumerate(pages)) + "</div>"

    views, month_options, year_options = "", "", ""
    for number, month in reversed(list(enumerate(months))):
        year = [m for m in months if m["year"] == month["year"]]
        month_options += f'<option value="m{number}">{MONTHS[month["month"] - 1]} {month["year"]}</option>'
        views += view(f"m{number}", month, year, number == len(months) - 1)
    for value in sorted({m["year"] for m in months}, reverse=True):
        year = [m for m in months if m["year"] == value]
        year_options += f'<option value="y{value}">{value} ({len(year)} mois importés)</option>'
        views += view(f"y{value}", merge(year), year, False)
    menu = "".join(
        f'<button class="menu" data-go="{n}">{name}</button>' for n, name in enumerate(
            ("Tableau de bord", "Revenus", "Budget type", "Budget du mois", "Épargne")))
    return (f'<!doctype html><html lang="fr"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>Outil interactif</title><style>{STYLE}</style></head><body>'
            f'<nav><b>Outil interactif</b>{menu}</nav>'
            '<main><div class="bar"><button data-mode="m">Mois</button><button data-mode="y">Année</button>'
            '<button data-step="1" title="Précédent">‹</button>'
            f'<select id="m">{month_options}</select><select id="y">{year_options}</select>'
            f'<button data-step="-1" title="Suivant">›</button></div>{views}</main>'
            f'<script>{SCRIPT}</script></body></html>')


def main() -> None:
    directory = Path(sys.argv[1]).expanduser() if len(sys.argv) > 1 else app.DEFAULT_IMPORT_DIRECTORY

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            # seul le navigateur de ce Mac, sur cette adresse, est servi
            host = self.headers.get("Host", "")
            if host != f"127.0.0.1:{self.server.server_port}" or self.path != "/":
                self.send_error(404)
                return
            try:
                page, status = build_page(directory), 200
            except Exception as exc:  # affiché dans la page plutôt que de couper le serveur
                page, status = f'<meta charset="utf-8"><p>Lecture impossible : {html.escape(str(exc))}</p>', 500
            body = page.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    address = f"http://127.0.0.1:{server.server_port}/"
    print(f"Outil interactif : {address}\nCtrl+C pour arrêter.")
    webbrowser.open(address)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
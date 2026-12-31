"""Outil interactif (consultation). Utilise app.py sans le modifier.

Lancement : python3 outil_interactif.py [dossier_des_csv]
"""

import html
import json
import re
import secrets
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
            "reference": source.get("Payment Reference", "").strip(),
            "balance": app.parse_amount(source.get("Solde (2)", "")),
            "internal": bool(source.get("__internal")),
            "reason": "automatique (N26)" if source.get("__internal") else "",
        })
    if not parsed:
        raise ValueError(f"Aucune opération lisible dans {directory}")
    app.mark_account_transfers(parsed)
    app.link_envelope_payments(parsed, app.read_learning_file(), learning)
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


def app_blocks(data, items, limits, hierarchy, current):
    """« Budget consommé » et « Paiements réguliers » : le code d'app.py."""
    regular, consumed = [], []
    for index, item in sorted(enumerate(items),
                              key=lambda e: app.GROUP_ORDER.get(e[1]["groupe"], 3)):
        ops = data["ops"].get(index, [])
        used = -sum(r["amount"] for r in ops)
        budget = limits[index] * data["count"]
        name = f'<em class="{item["groupe"]}"></em>{html.escape(item["nom"])}'
        target = app.euro(budget) if budget else "budget à définir"
        if item["section"] == "consomme":
            consumed.append((name, used, budget, target, ops, item))
        elif item["section"] == "regulier":
            regular.append((item, name, used, budget, target, ops))
    result = f'<section><h2>Budget consommé</h2>{app.rings_html(consumed, hierarchy)}</section>'
    if current is not None:  # « payé ou à venir » n'a de sens que sur un mois
        result += ('<section><h2>Paiements réguliers</h2>'
                   f'{app.compact_html(regular, current)}{app.payments_detail(regular)}</section>')
    return result


def view_html(data, items, limits, year_months, current, hierarchy):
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
    remarks = "".join(f"<p>{html.escape(a)}</p>" for a in alerts) or "<p>Rien à signaler.</p>"
    return (f'<div class="g4">{kpis}</div><section>À retenir{remarks}</section>'
            + app_blocks(data, items, limits, hierarchy, current)
            + f'<div class="g3">{groups}</div><div class="g2">'
            f'<section>Prévu / réel<svg viewBox="0 0 260 112">{bars}</svg>'
            '<small>Clair : prévu. Plein : réel.</small></section>'
            f'<section>Évolution sur l’année{chart_html(year_months)}</section></div>{other}')


def line_html(name, value, extra="", css="line"):
    return f'<div class="{css}"><span>{name}</span><span>{value}{extra}</span></div>'


SOURCE_COLORS = ("#1d9e75", "#3b7dd8", "#d99a2b", "#b0528f", "#7f77dd", "#2aa7b8", "#d85a30")


def income_html(data, year_months):
    """Revenus : total, répartition par source et barres mensuelles cliquables."""
    sources = defaultdict(float)
    for row in data["incomes"]:
        sources[(app.tag(row).strip(), row["label"])] += row["amount"]
    split, tiles = "", ""
    for position, ((account, label), value) in enumerate(sorted(sources.items(), key=lambda s: -s[1])):
        color = SOURCE_COLORS[position % len(SOURCE_COLORS)]
        share = value / data["income"] * 100
        split += f'<i style="flex:{share:.2f};background:{color}"></i>'
        tiles += (f'<div class="tile"><span style="color:{color}">●</span> {html.escape(label)}'
                  f'<b>{app.euro(value)}</b><small>{share:.0f} % · {html.escape(account)}</small></div>')
    total = sum(m["income"] for m in year_months)
    average = total / len(year_months)
    yearly = data["count"] > 1 or "id" not in data
    title, chip = "Revenus de l’année (mois importés)", ""
    if not yearly:
        gap = data["income"] - average
        title = f'Revenus de {MONTHS[data["month"] - 1]} {data["year"]}'
        chip = (f'<span class="chip{" low" if gap < -0.005 else ""}">'
                f'{"−" if gap < -0.005 else "+"} {app.euro(abs(gap))} par rapport à la moyenne</span>')
    top = max((m["income"] for m in year_months), default=0) or 1
    bars = ""
    for position, month in enumerate(year_months):
        height = max(month["income"], 0) / top * 90
        x = 8 + position * 30
        faded = not yearly and month["id"] != data["id"]
        bars += (f'<g class="month-bar" data-month="{month["id"]}" tabindex="0" role="button">'
                 f'<title>{MONTHS[month["month"] - 1]} : {app.euro(month["income"])}</title>'
                 f'<rect x="{x}" y="4" width="22" height="108" fill="transparent"/>'
                 f'<rect x="{x}" y="{100 - height:.0f}" width="22" height="{height:.0f}" rx="4" '
                 f'fill="#1d9e75" opacity="{.4 if faded else 1}"/>'
                 f'<text x="{x + 11}" y="112">{MONTHS[month["month"] - 1][:4]}</text></g>')
    line = 100 - average / top * 90
    others = "".join(line_html(f'{r["date"]:%d/%m} · {html.escape(app.tag(r) + r["label"])}',
                               app.euro(r["amount"]), css="line op") for r in data["refunds"])
    return (f'<section class="hero"><div><small>{title}</small><div class="big">{app.euro(data["income"])}</div>'
            f'{chip}</div><div><small>Moyenne mensuelle</small><b>{app.euro(average)}</b>'
            f'<small>Total sur {len(year_months)} mois : {app.euro(total)}</small></div></section>'
            '<section>D’où vient l’argent'
            + (f'<div class="split">{split}</div><div class="tiles">{tiles}</div>' if tiles
               else "<p>Aucune opération en catégorie Revenus.</p>")
            + '</section><section>Mois par mois <small>clique sur une barre</small>'
            f'<svg viewBox="0 0 368 116">{bars}<line x1="4" x2="364" y1="{line:.0f}" y2="{line:.0f}" '
            'stroke="var(--soft)" stroke-dasharray="4 4" pointer-events="none"/></svg>'
            '<small>Pointillés : moyenne</small></section>'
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


class Messages:
    """Remplace les fenêtres d'alerte d'app.py : messages renvoyés à la page."""

    def __init__(self):
        self.items = []

    def showwarning(self, title, message, **_):
        self.items.append(f"{title} : {message}")

    showerror = showinfo = showwarning

    def askyesno(self, *_, **__):
        return True  # la confirmation est déjà demandée dans la page


def operation_key(row) -> str:
    return f'{row["account"]}|{row["date"]:%Y-%m-%d}|{row["amount"]:.2f}|{row["label"]}'


class Controller:
    """Fenêtre d'app.py invisible : la page déclenche ses propres actions."""

    def __init__(self, directory: Path):
        self.directory = directory
        self.messages = app.messagebox = Messages()
        self.window = app.BudgetApp()
        self.window.withdraw()

    def reload(self):
        window = self.window
        window.learning = app.load_learning()
        window.categories_budgets = window.learning.get("categories_budgets", {})
        window.load_directory(self.directory)
        window.analyze()

    def envelope(self, action, keys) -> list[str]:
        """Associer, compter comme dépense, simple virement ou retour aux règles."""
        self.reload()
        everything = self.window.rows + self.window.internal_rows
        selected = [r for r in everything if operation_key(r) in keys]
        lines = [r for r in selected if r.get("envelope") and r["amount"] < 0]
        if not lines:
            return ["Coche au moins une ligne de sortie d’enveloppe."]
        data = app.read_learning_file()
        choices = data.get("envelope_choices", {})
        if action == "link":
            cards = [app.card_key(r) for r in selected
                     if not r.get("envelope") and not r["internal"] and r["amount"] < 0]
            if not cards and len(lines) == 1 and lines[0].get("proposal"):
                cards = [lines[0]["proposal"]]
            if not cards:
                return ["Coche aussi l’achat à associer."]
            for line in lines:
                choices[line["key"]] = {"mode": "link", "cards": cards}
        else:
            for line in lines:
                if action == "auto":
                    choices.pop(line["key"], None)
                else:
                    choices[line["key"]] = {"mode": action}
        app.save_learning({"envelope_choices": choices})
        return [f"{len(lines)} ligne(s) d’enveloppe mise(s) à jour."]

    def run(self, action, keys, category="", partner=False) -> list[str]:
        if action in ("link", "expense", "transfer", "auto"):
            return self.envelope(action, keys)
        if action not in ("learn", "once", "internal", "restore", "exclude"):
            raise ValueError("Action inconnue")
        window, done, skipped = self.window, 0, 0
        for key in keys:
            self.reload()
            self.messages.items.clear()
            row = next((r for r in window.rows + window.internal_rows
                        if operation_key(r) == key), None)
            if row is None or (row["internal"] != (action == "restore")):
                skipped += 1
                continue
            if action in ("learn", "once"):
                window.unknown_options = {"choix": row}
                window.unknown_var.set("choix")
                window.learn_category_var.set(category)
                window.learn_category() if action == "learn" else window.categorize_one_operation()
            elif action == "internal":
                window.set_internal([row], True)
            elif action == "restore":
                other = row.get("partner")
                window.set_internal([row, other] if partner and other else [row], False)
            else:
                window.category_operation_options = {"choix": row}
                window.category_operation_var.set("choix")
                window.exclude_operation()
            if self.messages.items:
                return list(self.messages.items)
            done += 1
        result = [f"{done} opération(s) traitée(s)."]
        if skipped:
            result.append(f"{skipped} ignorée(s) : introuvable(s) ou non concernée(s) par cette action.")
        return result


def operation_type(row) -> str:
    if row.get("proposal"):
        return "À confirmer"
    if row["internal"]:
        return "Virement"
    if row.get("pending"):
        return "Dépense (débit carte en attente)"
    return "Dépense" if row["amount"] < 0 else "Entrée"


def display_label(row) -> str:
    """Nom lisible d'un mouvement d'enveloppe (le libellé d'origine reste la clé)."""
    if not row.get("envelope") or not row["internal"] or row.get("proposal"):
        return row["label"]
    if row["amount"] > 0:
        return f'Alimentation {row["space"]}'
    if row.get("reason", "").startswith("rembourse"):
        return f'Remboursement : {row["label"]}'
    return f'Retrait de {row["space"]}'


def operations_page(rows, months, learning, token) -> str:
    """Page « Opérations » : la liste suit la période choisie en haut."""
    views = {m["key"]: (m["id"], m["year"]) for m in months}
    data = [{"k": operation_key(r), "d": f'{r["date"]:%d/%m}', "s": f'{r["date"]:%Y%m%d}',
             "a": app.euro(r["amount"]), "m": r["amount"], "c": app.tag(r).strip(), "n": r["account"],
             "l": display_label(r), "x": r.get("lines", []), "g": r["category"], "i": r["internal"],
             "r": r.get("reason", ""), "p": bool(r.get("partner")),
             "v": views[r["period"]][0], "y": str(views[r["period"]][1]),
             "t": operation_type(r), "w": r.get("route", ""), "e": bool(r.get("envelope")),
             "q": bool(r.get("proposal"))}
            for r in sorted(rows, key=lambda r: r["date"], reverse=True) if r.get("period") in views and not r.get("hidden")]
    payload = json.dumps({"rows": data, "unknown": app.UNKNOWN_CATEGORY, "token": token},
                         ensure_ascii=False).replace("<", "\\u003c")
    categories = "".join(f'<option value="{html.escape(c)}">'
                         for c in app.get_all_categories(learning, rows))
    accounts = "".join(f"<option>{html.escape(a)}</option>"
                       for a in sorted({r["account"] for r in rows}))
    return f"""<section><h2>Opérations</h2>
<div class="bar"><input type="search" id="q" placeholder="Rechercher">
<select id="account"><option value="">Tous les comptes</option>{accounts}</select>
<select id="status"><option value="">Toutes</option><option value="unknown">À catégoriser</option>
<option value="internal">Mouvements internes</option><option value="confirm">À confirmer</option></select>
<button id="clear">Effacer les filtres</button></div>
<div class="bar actions"><input id="category" list="categories" placeholder="Catégorie">
<datalist id="categories">{categories}</datalist>
<button data-action="learn">Apprendre</button><button data-action="once">Catégoriser uniquement</button>
<button data-action="internal">Mouvement interne</button><button data-action="restore">Rétablir</button>
<button data-action="exclude">Exclure</button></div>
<div class="bar actions">Enveloppes : <button data-action="link">Associer</button>
<button data-action="expense">C’est la dépense</button><button data-action="transfer">Simple virement</button>
<button data-action="auto">Choix automatique</button></div>
<p id="message" role="status"></p><p id="count"></p>
<div class="table"><table><thead><tr><th><input type="checkbox" id="every" title="Tout cocher"></th>
{''.join(f'<th>{name} <button class="col" data-col="{n}" title="Filtrer {name}">▾</button></th>' for n, name in enumerate(('Date', 'Montant', 'Compte', 'Libellé', 'Catégorie', 'Type')))}</tr></thead>
<tbody id="list"></tbody></table></div><div id="menu" hidden></div></section>
<script type="application/json" id="operations">{payload}</script>"""


OPERATIONS_SCRIPT = """
var store=JSON.parse(document.getElementById('operations').textContent),checked=new Set();
function el(id){return document.getElementById(id)}
var saved0=JSON.parse(sessionStorage.getItem('state')||'null');
var excluded=[0,1,2,3,4,5].map(function(i){return new Set(saved0&&saved0.filters&&saved0.filters[i]||[])});
function cell(r,i){return [r.d,r.a,r.w||r.c,r.l,r.i?'Interne · '+r.r:r.g,r.t][i]}
function base(){var v=el(mode).value,q=el('q').value.toLowerCase(),a=el('account').value,s=el('status').value;
return store.rows.filter(function(r){return (mode==='m'?r.v===v:'y'+r.y===v)&&(!a||r.n===a)
&&(!q||(r.l+' '+r.g+' '+r.a).toLowerCase().includes(q))
&&(s==='confirm'?r.q:s==='internal'?r.i:s==='unknown'?!r.i&&r.g===store.unknown:true)})}
function passes(r,except){return excluded.every(function(set,i){return i===except||!set.has(cell(r,i))})}
function list(){var found=base().filter(function(r){return passes(r,-1)});
var body=el('list');body.textContent='';checked.clear();el('every').checked=false;
found.forEach(function(r){var tr=body.insertRow(),box=document.createElement('input');box.type='checkbox';
box.dataset.key=r.k;box.onchange=function(){box.checked?checked.add(r):checked.delete(r)};
tr.insertCell().appendChild(box);[0,1,2,3,4,5].forEach(function(i){var td=tr.insertCell();
if(i===5){var m=cell(r,5).match(/^([^(]+?)(?: \\((.*)\\))?$/),badge=make('span',m[1]);
badge.className='badge '+({'Dépense':'dp','Virement':'vi','À confirmer':'ac','Entrée':'en'}[m[1]]||'vi');
td.appendChild(badge);if(m[2]){var note=make('div',m[2]);note.className='note';td.appendChild(note)}return}
td.textContent=cell(r,i);
if(i===3&&r.x.length){var more=make('button','▸'),box2=make('div');more.className='more';box2.hidden=true;box2.className='note';
more.title='Voir les lignes du CSV';r.x.forEach(function(t){box2.appendChild(make('div','CSV : '+t))});
more.onclick=function(){box2.hidden=!box2.hidden;more.textContent=box2.hidden?'▸':'▾'};
td.appendChild(more);td.appendChild(box2)}})});
el('count').textContent=found.length+' opération(s)';
document.querySelectorAll('.col').forEach(function(b){b.classList.toggle('active',excluded[b.dataset.col].size>0)})}
function make(tag,text){var e=document.createElement(tag);if(text)e.textContent=text;return e}
function openMenu(button){var col=Number(button.dataset.col),menu=el('menu');
if(!menu.hidden&&menu.dataset.col===String(col)){menu.hidden=true;return}
menu.dataset.col=col;menu.textContent='';menu.hidden=false;
var values=new Map();base().filter(function(r){return passes(r,col)}).forEach(function(r){
values.set(cell(r,col),col===0?r.s:col===1?r.m:cell(r,col))});
var sorted=Array.from(values).sort(function(x,y){
return col===1?x[1]-y[1]:col===0?y[1].localeCompare(x[1]):x[1].localeCompare(y[1],'fr')});
var search=make('input');search.type='search';search.placeholder='Chercher une valeur';menu.appendChild(search);
var bar=make('div');bar.className='bar';menu.appendChild(bar);var options=make('div');options.className='values';
function shown(){return Array.from(options.children).filter(function(l){return !l.hidden})}
[['Tout cocher',true],['Tout décocher',false]].forEach(function(c){var b=make('button',c[0]);bar.appendChild(b);
b.onclick=function(){shown().forEach(function(l){var box=l.firstChild;box.checked=c[1];box.onchange()})}});
sorted.forEach(function(entry){var value=entry[0],label=make('label'),box=make('input');box.type='checkbox';
box.checked=!excluded[col].has(value);box.onchange=function(){
box.checked?excluded[col].delete(value):excluded[col].add(value);list()};
label.appendChild(box);label.appendChild(document.createTextNode(' '+value));options.appendChild(label)});
menu.appendChild(options);
search.oninput=function(){var text=search.value.toLowerCase();Array.from(options.children).forEach(function(l){
l.hidden=!l.textContent.toLowerCase().includes(text)})};
var only=make('button','Garder seulement le résultat de la recherche');bar.appendChild(only);
only.onclick=function(){Array.from(options.children).forEach(function(l){
var box=l.firstChild;box.checked=!l.hidden;box.onchange()})};
var rect=button.getBoundingClientRect();
menu.style.left=Math.max(8,Math.min(rect.left,window.innerWidth-290))+'px';
menu.style.top=Math.min(rect.bottom+4,Math.max(8,window.innerHeight-360))+'px';search.focus()}
document.querySelectorAll('.col').forEach(function(b){b.onclick=function(e){e.stopPropagation();openMenu(b)}});
el('menu').onclick=function(e){e.stopPropagation()};
document.addEventListener('click',function(){el('menu').hidden=true});
document.addEventListener('keydown',function(e){if(e.key==='Escape')el('menu').hidden=true});
el('clear').onclick=function(){excluded.forEach(function(set){set.clear()});
['q','account','status'].forEach(function(id){el(id).value=''});el('menu').hidden=true;list()};
el('every').onchange=function(){el('list').querySelectorAll('input').forEach(function(b){
b.checked=el('every').checked;b.onchange()})};
['q','account','status'].forEach(function(id){el(id).oninput=list});
document.querySelectorAll('[data-action]').forEach(function(button){button.onclick=function(){
var rows=Array.from(checked),action=button.dataset.action,category=el('category').value.trim();
if(!rows.length){el('message').textContent='Coche au moins une opération.';return}
if((action==='learn'||action==='once')&&!category){el('message').textContent='Saisis une catégorie.';return}
if(action==='exclude'&&!confirm('Repasser ces opérations à « À catégoriser » ?'))return;
var partner=action==='restore'&&rows.some(function(r){return r.p})&&confirm('Rétablir aussi l’autre côté des virements ?');
el('message').textContent='Enregistrement…';
document.querySelectorAll('[data-action]').forEach(function(b){b.disabled=true});
fetch('/action',{method:'POST',headers:{'Content-Type':'application/json','X-Token':store.token},
body:JSON.stringify({action:action,keys:rows.map(function(r){return r.k}),category:category,partner:partner})})
.then(function(res){return res.json()}).then(function(res){
sessionStorage.setItem('state',JSON.stringify({mode:mode,page:page,view:el(mode).value,
q:el('q').value,account:el('account').value,status:el('status').value,filters:excluded.map(function(x){return Array.from(x)}),message:res.messages.join(' ')}));
location.reload()}).catch(function(){el('message').textContent='Échec : l’outil est-il toujours lancé ?'})}});
"""


STYLE = """:root{color-scheme:light dark;--bg:#f0eee6;--card:#faf9f5;--text:#3d3929;--soft:#73705f;--line:#e3dfd3;--paid:#e4eee3}
@media (prefers-color-scheme:dark){:root{--bg:#262624;--card:#30302e;--text:#f0eee6;--soft:#b0ada0;--line:#46453f;--paid:#2c3b30}}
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
.hero{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:flex-end;gap:12px}
.big{font:600 36px Georgia,serif}.chip{display:inline-block;border:1px solid #1d9e75;border-radius:14px;padding:3px 10px;font-size:12px}
.chip.low{border-color:#d85a30}.split{display:flex;height:16px;gap:3px;margin:10px 0}.split i{border-radius:5px}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:8px}
.tile{border:1px solid var(--line);border-radius:10px;padding:10px;overflow-wrap:anywhere}.month-bar{cursor:pointer}
h2{font-size:16px;margin:0 0 8px}
em{display:inline-block;width:8px;height:8px;border-radius:50%;margin:0 7px 0 3px}
.obligatoire{background:#d85a30}.preferable{background:#7f77dd}.plaisir{background:#1d9e75}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:8px}
.rings{text-align:center}.rings svg{width:120px;margin:4px auto}.rings text{fill:var(--text)}
.rings svg text:first-of-type{font-size:15px;font-weight:600}.rings text.alert{fill:#c2482b}
.legend{text-align:left;border-top:1px solid var(--line);margin:4px 0 10px;padding-top:8px}
.key{display:inline-block;width:12px;height:12px;border-radius:3px;margin-right:8px}
.info{width:18px;height:18px;margin-left:6px;padding:0;border-radius:50%;border:1px solid var(--soft);color:var(--soft);font:italic 12px Georgia,serif;cursor:pointer}
.seg{display:flex;gap:3px;margin:6px 0 10px}.seg i{flex:1;height:6px;border-radius:3px}
.seg.part i{background:linear-gradient(90deg,#1d9e75 var(--part),var(--line) var(--part))}
.compact{columns:2 250px;column-gap:6px}
.thin{break-inside:avoid;margin-bottom:6px;display:flex;justify-content:space-between;align-items:center;gap:8px;padding:6px 10px;border:1px dashed var(--soft);border-radius:8px}
.thin strong{white-space:nowrap}.thin.paid{border:1px solid #1d9e75;background:var(--paid)}
.thin.partial{border:1px solid #1d9e75;background:linear-gradient(90deg,var(--paid) var(--part),transparent var(--part))}
.hide,details[open] .show{display:none}details[open] .hide{display:inline}
.bar{flex-wrap:wrap}.table{overflow-x:auto}table{width:100%;border-collapse:collapse;font-size:13px}
th,td{text-align:left;padding:5px 6px;border-bottom:1px solid var(--line)}td:nth-child(3){white-space:nowrap;text-align:right}
td:nth-child(5){overflow-wrap:anywhere}button:disabled{opacity:.5}
.badge{display:inline-block;border-radius:10px;padding:1px 9px;font-size:12px;white-space:nowrap}
.badge.dp{background:#f8e4dc;color:#8a3216}.badge.vi{background:#e9e7df;color:#4f4c41}
.badge.ac{background:#fbeccb;color:#7a5200}.badge.en{background:#e4eee3;color:#14694f}
.note{font-size:11px;color:var(--soft)}button.more{padding:0 6px;margin-left:6px;border-radius:6px}
button.col{padding:0 6px;border-radius:6px}button.col.active{background:var(--text);color:var(--card)}
#menu{position:fixed;z-index:5;width:270px;max-height:340px;overflow:auto;background:var(--card);border:1px solid var(--soft);border-radius:10px;padding:8px}
#menu[hidden]{display:none}#menu input[type=search]{width:100%;box-sizing:border-box;margin-bottom:6px}
#menu .bar button{font-size:12px;padding:3px 8px}#menu label{display:block;padding:2px 0;overflow-wrap:anywhere}#menu label[hidden]{display:none}
@media (max-width:700px){body{display:block}nav{width:auto;margin-bottom:10px}}"""

SCRIPT = """var mode='m',page='0';
function all(q){return document.querySelectorAll(q)}
function show(){var s=document.getElementById(mode);
all('.bar > select[id]').forEach(function(x){x.hidden=x!==s});
all('.view').forEach(function(v){v.hidden=v.id!==s.value});
all('[data-page]').forEach(function(p){p.hidden=p.dataset.page!==page});
all('[data-go]').forEach(function(b){b.setAttribute('aria-pressed',b.dataset.go===page)});
all('[data-mode]').forEach(function(b){b.setAttribute('aria-pressed',b.dataset.mode===mode)});list()}
all('[data-go]').forEach(function(b){b.onclick=function(){page=b.dataset.go;el('menu').hidden=true;show()}});
all('[data-mode]').forEach(function(b){b.onclick=function(){mode=b.dataset.mode;show()}});
all('[data-step]').forEach(function(b){b.onclick=function(){var s=document.getElementById(mode);
var i=s.selectedIndex+Number(b.dataset.step);if(i>=0&&i<s.options.length){s.selectedIndex=i;show()}}});
all('.bar > select[id]').forEach(function(s){s.onchange=show});
all('.month-bar').forEach(function(g){g.onclick=function(){mode='m';
document.getElementById('m').value=g.dataset.month;show()};
g.onkeydown=function(e){if(e.key==='Enter')g.onclick()}});
all('input[type=search]:not([id]), select.filter').forEach(function(field){field.oninput=function(){
var box=field.closest('[data-page]'),text=box.querySelector('input').value.toLowerCase(),
group=box.querySelector('select').value;
box.querySelectorAll('.post').forEach(function(p){
p.hidden=!(p.dataset.search.includes(text)&&(!group||p.dataset.group===group))})}});
var saved=JSON.parse(sessionStorage.getItem('state')||'null');
if(saved){sessionStorage.removeItem('state');mode=saved.mode;page=saved.page;
var sel=el(mode);if(Array.from(sel.options).some(function(o){return o.value===saved.view}))sel.value=saved.view;
['q','account','status'].forEach(function(id){el(id).value=saved[id]});el('message').textContent=saved.message}
show()"""


def build_page(directory: Path, token: str = "") -> str:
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
        pages = (view_html(data, items, limits, year, current, hierarchy), income_html(data, year),
                 budget_type, month_budget_html(data, items, limits),
                 savings_html(balances, obligatory))
        body = "".join(f'<div data-page="{n}">{content}</div>' for n, content in enumerate(pages))
        body = body.replace('id="legende', f'id="{identifier}-legende').replace(
            "getElementById('legende", f"getElementById('{identifier}-legende")
        return f'<div class="view" id="{identifier}">{body}</div>'

    views, month_options, year_options = "", "", ""
    for number, month in enumerate(months):
        month["id"] = f"m{number}"
    for number, month in reversed(list(enumerate(months))):
        year = [m for m in months if m["year"] == month["year"]]
        month_options += f'<option value="m{number}">{MONTHS[month["month"] - 1]} {month["year"]}</option>'
        views += view(f"m{number}", month, year, number == len(months) - 1)
    for value in sorted({m["year"] for m in months}, reverse=True):
        year = [m for m in months if m["year"] == value]
        year_options += f'<option value="y{value}">{value} ({len(year)} mois importés)</option>'
        views += view(f"y{value}", merge(year), year, None)
    menu = "".join(
        f'<button class="menu" data-go="{n}">{name}</button>' for n, name in enumerate(
            ("Tableau de bord", "Revenus", "Budget type", "Budget du mois", "Épargne", "Opérations")))
    return (f'<!doctype html><html lang="fr"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>Outil interactif</title><style>{STYLE}</style></head><body>'
            f'<nav><b>Outil interactif</b>{menu}</nav>'
            '<main><div class="bar"><button data-mode="m">Mois</button><button data-mode="y">Année</button>'
            '<button data-step="1" title="Précédent">‹</button>'
            f'<select id="m">{month_options}</select><select id="y">{year_options}</select>'
            f'<button data-step="-1" title="Suivant">›</button></div>{views}'
            f'<div data-page="5">{operations_page(rows, months, learning, token)}</div></main>'
            f'<script>{OPERATIONS_SCRIPT}{SCRIPT}</script></body></html>')


def main() -> None:
    directory = Path(sys.argv[1]).expanduser() if len(sys.argv) > 1 else app.DEFAULT_IMPORT_DIRECTORY

    controller = Controller(directory)
    token = secrets.token_hex(16)

    class Handler(BaseHTTPRequestHandler):
        def local(self) -> bool:
            # seul le navigateur de ce Mac, sur cette adresse, est servi
            return self.headers.get("Host", "") == f"127.0.0.1:{self.server.server_port}"

        def reply(self, status, content_type, content):
            body = content.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if not self.local() or self.path != "/":
                self.send_error(404)
                return
            try:
                page, status = build_page(directory, token), 200
            except Exception as exc:  # affiché dans la page plutôt que de couper le serveur
                page, status = f'<meta charset="utf-8"><p>Lecture impossible : {html.escape(str(exc))}</p>', 500
            self.reply(status, "text/html", page)

        def do_POST(self):
            # le jeton empêche un autre site de modifier les données
            if (not self.local() or self.path != "/action"
                    or self.headers.get("X-Token") != token):
                self.send_error(403)
                return
            try:
                data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                messages, status = controller.run(
                    data["action"], data["keys"], str(data.get("category", "")).strip(),
                    bool(data.get("partner"))), 200
            except Exception as exc:
                messages, status = [f"Action impossible : {exc}"], 500
            self.reply(status, "application/json", json.dumps({"messages": messages}))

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
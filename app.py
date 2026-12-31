#!/usr/bin/env python3
"""Application locale pour analyser des opérations bancaires CSV."""

from __future__ import annotations

import csv
import html
import json
import os
import re
from difflib import SequenceMatcher
import subprocess
import sys
import tkinter as tk
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from tkinter import filedialog, messagebox, ttk


DATE_FORMATS = (
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%d/%m/%Y",
    "%d-%m-%Y",
    "%d.%m.%Y",
    "%d/%m/%y",
)
UNKNOWN_CATEGORY = "À catégoriser"
LEARNING_FILE = Path(__file__).with_name("learned_categories.json")
PROJECT_ROOT = Path(__file__).resolve().parent
DEFAULT_IMPORT_DIRECTORY = Path.home() / "Downloads" / "imports operations"
DEFAULT_PERIOD_TRIGGER_SETTINGS = {
    "day_start": 25,
    "day_end": 30,
    "minimum_amount": 3000.0,
    "excluded_operations": [],
}


def parse_amount(value: str) -> float | None:
    """Convertit un montant français ou international en nombre."""
    text = value.strip().replace("\u00a0", "").replace(" ", "")
    text = text.replace("€", "").replace("$", "")
    negative_parentheses = text.startswith("(") and text.endswith(")")
    text = text.replace("(", "").replace(")", "")
    if not text:
        return None

    if "," in text and "." in text:
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif "," in text:
        text = text.replace(".", "").replace(",", ".")

    try:
        amount = float(text)
    except ValueError:
        return None
    return -abs(amount) if negative_parentheses else amount


def parse_date(value: str) -> datetime | None:
    """Analyse une date avec les formats courants."""
    text = value.strip()
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            pass
    return None


def detect_column(headers: list[str], patterns: tuple[str, ...]) -> str:
    """Choisit une colonne probable à partir de son titre."""
    normalized = [(header, header.casefold()) for header in headers]
    for pattern in patterns:
        for header, lower in normalized:
            if pattern in lower:
                return header
    return ""


def normalize_label(label: str) -> str:
    """Normalise un libellé pour retrouver une opération similaire."""
    normalized = re.sub(r"[^\w\s]", " ", label.casefold(), flags=re.UNICODE)
    normalized = re.sub(r"\s+", " ", normalized).strip()
    return normalized


def get_all_categories(
    learning: dict,
    rows: list[dict] | None = None,
) -> list[str]:
    """Retourne toutes les catégories connues, même sans opération."""
    categories = set(learning.get("category_names", []))
    categories.update(learning.get("category_hierarchy", {}).keys())
    categories.update(learning.get("category_hierarchy", {}).values())
    categories.update(learning.get("labels", {}).values())
    categories.update(learning.get("merchants", {}).values())
    for row in rows or []:
        category = row.get("category", "")
        if category and category != UNKNOWN_CATEGORY:
            categories.add(category)
    deleted = {
        category.casefold()
        for category in learning.get("deleted_categories", [])
    }
    return sorted(
        (category for category in categories if category.casefold() not in deleted),
        key=str.casefold,
    )


def set_category_parent(
    learning: dict,
    category: str,
    parent: str | None,
) -> dict:
    """Range une catégorie sous un parent, avec protection contre les cycles."""
    category = category.strip()
    parent = parent.strip() if parent else None
    if not category:
        raise ValueError("Le nom de la catégorie est obligatoire.")
    if parent == category:
        raise ValueError("Une catégorie ne peut pas être son propre parent.")

    updated = {
        "labels": dict(learning.get("labels", {})),
        "merchants": dict(learning.get("merchants", {})),
        "deleted_categories": list(learning.get("deleted_categories", [])),
        "excluded_operations": list(learning.get("excluded_operations", [])),
        "operation_categories": dict(
            learning.get("operation_categories", {})
        ),
        "period_trigger_settings": normalize_period_trigger_settings(
            learning.get("period_trigger_settings")
        ),
        "category_names": sorted(
            set(learning.get("category_names", [])) | {category},
            key=str.casefold,
        ),
        "category_hierarchy": dict(learning.get("category_hierarchy", {})),
    }
    if parent:
        updated["category_names"] = sorted(
            set(updated["category_names"]) | {parent},
            key=str.casefold,
        )
        cursor = parent
        while cursor:
            if cursor == category:
                raise ValueError("Ce rangement créerait une boucle de catégories.")
            cursor = updated["category_hierarchy"].get(cursor)
        updated["category_hierarchy"][category] = parent
    else:
        updated["category_hierarchy"].pop(category, None)
    return updated


def category_hierarchy_lines(
    learning: dict,
    rows: list[dict] | None = None,
) -> list[str]:
    """Construit une arborescence lisible des catégories."""
    categories = get_all_categories(learning, rows)
    hierarchy = learning.get("category_hierarchy", {})
    children: dict[str, list[str]] = {}
    for child, parent in hierarchy.items():
        if child in categories and parent in categories:
            children.setdefault(parent, []).append(child)

    roots = [
        category
        for category in categories
        if category not in hierarchy
    ]
    lines: list[str] = []

    def add(category: str, depth: int) -> None:
        lines.append(f"{'    ' * depth}• {category}")
        for child in sorted(children.get(category, []), key=str.casefold):
            add(child, depth + 1)

    for root in sorted(roots, key=str.casefold):
        add(root, 0)
    return lines


def category_relationship(
    hierarchy: dict[str, str],
    category: str,
) -> str:
    """Décrit les enfants directs ou le chemin jusqu'au rang 1."""
    if category not in hierarchy:
        children = sorted(
            child
            for child, parent in hierarchy.items()
            if parent == category
        )
        if not children:
            return "Catégorie principale sans sous-catégorie."
        return "Sous-catégories : " + ", ".join(children)

    path = [category]
    cursor = category
    seen = {cursor}
    while cursor in hierarchy:
        parent = hierarchy[cursor]
        if parent in seen:
            break
        seen.add(parent)
        path.append(parent)
        cursor = parent
    return "Chemin : " + " > ".join(reversed(path))


def apply_category_hierarchy(
    rows: list[dict],
    hierarchy: dict[str, str],
) -> None:
    for row in rows:
        row["parent"] = hierarchy.get(row.get("category", ""))


def category_display_entries(
    categories: dict[str, float],
    hierarchy: dict[str, str],
) -> list[tuple[str, float, int]]:
    """Retourne les totaux par catégorie avec leur niveau d'arborescence."""
    totals = dict(categories)
    for category, value in categories.items():
        parent = hierarchy.get(category)
        while parent:
            totals[parent] = totals.get(parent, 0) + value
            parent = hierarchy.get(parent)

    children: dict[str, list[str]] = {}
    for child, parent in hierarchy.items():
        if child in totals and parent in totals:
            children.setdefault(parent, []).append(child)

    roots = [
        category
        for category in totals
        if hierarchy.get(category) is None
        or hierarchy.get(category) not in totals
    ]
    entries: list[tuple[str, float, int]] = []

    def add(category: str, depth: int) -> None:
        entries.append((category, totals[category], depth))
        for child in sorted(children.get(category, []), key=str.casefold):
            add(child, depth + 1)

    for root in sorted(roots, key=str.casefold):
        add(root, 0)
    return entries


def rank_one_totals(
    categories: dict[str, float],
    hierarchy: dict[str, str],
) -> dict[str, float]:
    """Agrège les sous-catégories dans leur racine de rang 1."""
    totals: dict[str, float] = {}
    for category, value in categories.items():
        root = category
        seen = {root}
        while hierarchy.get(root) and hierarchy[root] not in seen:
            seen.add(hierarchy[root])
            root = hierarchy[root]
        totals[root] = totals.get(root, 0) + value
    return {
        category: value
        for category, value in totals.items()
        if value > 0
    }


def root_category(
    category: str,
    hierarchy: dict[str, str],
) -> str:
    """Retourne la catégorie racine de rang 1."""
    root = category
    seen = {root}
    while hierarchy.get(root) and hierarchy[root] not in seen:
        seen.add(hierarchy[root])
        root = hierarchy[root]
    return root


def pie_chart_html(
    title: str,
    totals: dict[str, float],
    positive: bool = False,
    show_details: bool = True,
    interactive: bool = False,
) -> str:
    """Construit un camembert CSS autonome."""
    colors = [
        "#c44d50", "#4f78b5", "#cf8b24", "#8067b7",
        "#8067b7", "#2a9d8f", "#e76f51", "#6c757d",
    ]
    positive_colors = [
        "#1f7a54", "#3b9f68", "#67b985", "#8dcc9f",
        "#aad9b7", "#2f8f55", "#55ad78", "#78c493",
    ]
    entries = sorted(totals.items(), key=lambda item: item[1], reverse=True)
    total = sum(value for _, value in entries)
    if total <= 0:
        return (
            f'<div class="chart-card"><h2>{html.escape(title)}</h2>'
            '<p>Aucune donnée.</p></div>'
        )

    chart_id = "expense-pie" if interactive else "income-pie"
    data_json = json.dumps(
        [{"name": name, "value": value} for name, value in entries],
        ensure_ascii=False,
    )
    cursor = 0.0
    stops = []
    legend = []
    for index, (name, value) in enumerate(entries):
        color = (
            positive_colors[index % len(positive_colors)]
            if positive
            else colors[index % len(colors)]
        )
        start = cursor
        cursor += value / total * 100
        stops.append(f"{color} {start:.2f}% {cursor:.2f}%")
        percent = value / total * 100
        checkbox = (
            f'<input type="checkbox" checked '
            f'data-pie="{chart_id}" data-name="{html.escape(name, quote=True)}">'
            if interactive
            else ""
        )
        legend.append(
            '<div class="legend-row">'
            f'{checkbox}'
            f'<i style="background:{color}"></i>'
            f'<span>{html.escape(name)}</span>'
            f'<b>{percent:.1f}% · {euro(value)}</b>'
            '</div>'
        )

    return (
        f'<div class="chart-card" data-pie-card="{chart_id}">'
        f'<h2>{html.escape(title)}</h2>'
        '<div class="pie-layout">'
        f'<div class="pie" data-pie="{chart_id}" '
        f'data-values="{html.escape(data_json, quote=True)}" '
        f'style="background:conic-gradient({",".join(stops)})"></div>'
        f'<div class="legend">{"".join(legend)}</div>'
        '</div></div>'
    )


def operation_exclusion_key(
    date: datetime,
    amount: float,
    label: str,
) -> str:
    """Clé persistante pour exclure une opération précise."""
    return "|".join((
        date.date().isoformat(),
        f"{amount:.2f}",
        normalize_label(label),
    ))


def operation_category_key(
    date: datetime,
    amount: float,
    label: str,
) -> str:
    """Clé persistante pour une catégorisation ponctuelle."""
    return operation_exclusion_key(date, amount, label)


def permanent_rules(learning: dict) -> list[tuple[str, str, str]]:
    """Retourne les règles permanentes sous forme (clé, libellé, catégorie)."""
    rules: dict[tuple[str, str], tuple[str, str]] = {}
    for key, category in learning.get("labels", {}).items():
        rules.setdefault(
            (key.casefold(), category.casefold()),
            (key, category),
        )
    for key, category in learning.get("merchants", {}).items():
        rules.setdefault(
            (key.casefold(), category.casefold()),
            (key, category),
        )
    return [
        (f"rule:{label}", label, category)
        for _, (label, category) in sorted(
            rules.items(),
            key=lambda item: item[1][0].casefold(),
        )
    ]


def remove_permanent_rule(
    learning: dict,
    rule_key: str,
) -> dict:
    """Supprime une règle permanente tout en conservant les autres données."""
    rule_type, key = rule_key.split(":", 1)
    updated = {
        "labels": dict(learning.get("labels", {})),
        "merchants": dict(learning.get("merchants", {})),
        "deleted_categories": list(learning.get("deleted_categories", [])),
        "excluded_operations": list(learning.get("excluded_operations", [])),
        "operation_categories": dict(learning.get("operation_categories", {})),
        "category_names": list(learning.get("category_names", [])),
        "category_hierarchy": dict(learning.get("category_hierarchy", {})),
        "period_trigger_settings": normalize_period_trigger_settings(
            learning.get("period_trigger_settings")
        ),
    }
    if rule_type == "rule":
        updated["labels"].pop(key, None)
        updated["merchants"].pop(key, None)
    elif rule_type == "label":
        updated["labels"].pop(key, None)
    elif rule_type == "merchant":
        updated["merchants"].pop(key, None)
    else:
        raise ValueError("Type de règle inconnu.")
    return updated


def filter_categories(categories: list[str], typed: str) -> list[str]:
    """Filtre les catégories sans modifier la saisie utilisateur."""
    prefix = typed.strip().casefold()
    if not prefix:
        return sorted(categories, key=str.casefold)
    return sorted(
        (category for category in categories if prefix in category.casefold()),
        key=str.casefold,
    )


def normalize_category(category: str) -> str:
    """Normalise les noms de catégories issus de la banque."""
    normalized = category.strip()
    if normalized.casefold() == "carburant":
        return "Carburants"
    return normalized


def is_supermarket_payment(label: str, amount: float | None) -> bool:
    """Détecte un paiement magasin, hors virement interne."""
    if amount is None or amount >= 0:
        return False
    lower = label.casefold()
    if lower.startswith("vir "):
        return False
    return bool(re.search(
        r"auchan|e\.?\s*leclerc|intermarch[eé]",
        lower,
    ))


def merchant_key(label: str) -> str:
    """Retire les dates, numéros de carte et montants pour isoler le marchand."""
    key = label.casefold()
    key = re.sub(r"\b\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?\b", " ", key)
    key = re.sub(r"\b(?:cb\s*[*]?\s*|carte\s*)\d+\b", " ", key)
    key = re.sub(r"\b\d{5,}\b", " ", key)
    key = re.sub(r"\b\d+\b", " ", key)
    key = re.sub(r"[^\w\s]", " ", key)
    return re.sub(r"\s+", " ", key).strip()


def normalize_period_trigger_settings(settings: dict | None) -> dict:
    """Valide les critères de découpage des périodes."""
    source = settings or {}
    day_start = int(source.get("day_start", DEFAULT_PERIOD_TRIGGER_SETTINGS["day_start"]))
    day_end = int(source.get("day_end", DEFAULT_PERIOD_TRIGGER_SETTINGS["day_end"]))
    minimum_amount = float(
        source.get(
            "minimum_amount",
            DEFAULT_PERIOD_TRIGGER_SETTINGS["minimum_amount"],
        )
    )
    excluded = source.get("excluded_operations", [])
    if not 1 <= day_start <= day_end <= 31:
        raise ValueError("Les jours doivent être compris entre 1 et 31.")
    if minimum_amount < 0:
        raise ValueError("Le montant minimum doit être positif.")
    return {
        "day_start": day_start,
        "day_end": day_end,
        "minimum_amount": minimum_amount,
        "excluded_operations": list(excluded)
        if isinstance(excluded, list)
        else [],
    }


def period_trigger_candidates(
    rows: list[dict],
    settings: dict,
) -> list[dict]:
    """Retourne les opérations qui peuvent déclencher une période."""
    settings = normalize_period_trigger_settings(settings)
    excluded = set(settings["excluded_operations"])
    return [
        row
        for row in period_trigger_matches(rows, settings)
        if operation_exclusion_key(
            row["date"],
            row["amount"],
            row["label"],
        ) not in excluded
    ]


def period_trigger_matches(
    rows: list[dict],
    settings: dict,
) -> list[dict]:
    """Retourne les opérations correspondant aux critères, avant exclusions."""
    settings = normalize_period_trigger_settings(settings)
    return [
        row
        for row in rows
        if row["amount"] > settings["minimum_amount"]
        and not row.get("internal")
        and settings["day_start"] <= row["date"].day <= settings["day_end"]
    ]


def assign_periods(
    rows: list[dict],
    settings: dict | None = None,
) -> list[dict]:
    """Regroupe les opérations entre deux déclencheurs configurés."""
    settings = normalize_period_trigger_settings(settings)
    candidates = period_trigger_candidates(rows, settings)
    anchors = sorted({
        row["date"].date()
        for row in candidates
    })
    if not anchors:
        raise ValueError(
            "Aucune opération positive ne correspond aux critères de période."
        )

    latest_date = max(row["date"].date() for row in rows)
    periods = []
    for index, start in enumerate(anchors):
        end = anchors[index + 1] if index + 1 < len(anchors) else latest_date + timedelta(days=1)
        if end <= start:
            continue
        key = start.isoformat()
        periods.append({
            "key": key,
            "start": start,
            "end": end,
            "label": (
                f"{start.strftime('%d/%m/%Y')} → {(end - timedelta(days=1)).strftime('%d/%m/%Y')}"
                # La dernière période va jusqu'à la dernière opération connue.
                + (" (en cours)" if index == len(anchors) - 1 else "")
            ),
        })
        for row in rows:
            row_date = row["date"].date()
            if start <= row_date < end:
                row["period"] = key
    return periods


def load_learning() -> dict[str, dict[str, str]]:
    """Charge les apprentissages locaux sans dépendance externe."""
    try:
        data = json.loads(LEARNING_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {
            "labels": {},
            "merchants": {},
            "deleted_categories": [],
            "excluded_operations": [],
            "operation_categories": {},
            "category_names": [],
            "category_hierarchy": {},
            "period_trigger_settings": dict(DEFAULT_PERIOD_TRIGGER_SETTINGS),
        }
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"Le fichier d’apprentissage est invalide : {LEARNING_FILE}"
        ) from exc
    deleted_categories = data.get("deleted_categories", [])
    return {
        "labels": data.get("labels", {}),
        "merchants": data.get("merchants", {}),
        "deleted_categories": deleted_categories if isinstance(deleted_categories, list) else [],
        "excluded_operations": data.get("excluded_operations", [])
        if isinstance(data.get("excluded_operations", []), list)
        else [],
        "operation_categories": data.get("operation_categories", {})
        if isinstance(data.get("operation_categories", {}), dict)
        else {},
        "category_names": data.get("category_names", [])
        if isinstance(data.get("category_names", []), list)
        else [],
        "category_hierarchy": data.get("category_hierarchy", {})
        if isinstance(data.get("category_hierarchy", {}), dict)
        else {},
        "categories_budgets": data.get("categories_budgets", {})
        if isinstance(data.get("categories_budgets", {}), dict)
        else {},
        "period_trigger_settings": normalize_period_trigger_settings(
            data.get("period_trigger_settings")
        ),
    }


def save_learning(learning: dict[str, dict[str, str]]) -> None:
    """Sauvegarde les catégories apprises sur cet appareil."""
    merged = {**read_learning_file(), **learning}
    LEARNING_FILE.write_text(
        json.dumps(merged, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


INTERNAL_CATEGORY = "Mouvement interne"


def read_learning_file() -> dict:
    try:
        return json.loads(LEARNING_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def internal_key(row: dict) -> str:
    return row["account"] + "|" + operation_exclusion_key(
        row["date"], row["amount"], row["label"])


def apply_internal_choices(rows: list[dict], data: dict) -> None:
    """Les choix manuels passent avant les règles automatiques."""
    operations = data.get("internal_operations", {})
    labels = set(data.get("internal_labels", []))
    for row in rows:
        key = internal_key(row)
        if key in operations:
            row["internal"], row["reason"] = operations[key], "manuel"
        elif normalize_label(row["label"]) in labels:
            row["internal"], row["reason"] = True, "règle sur le libellé"


def remove_category(learning: dict, category: str) -> dict:
    """Retire une catégorie des apprentissages et la marque supprimée."""
    updated = {
        "labels": dict(learning.get("labels", {})),
        "merchants": dict(learning.get("merchants", {})),
        "deleted_categories": sorted(
            set(learning.get("deleted_categories", [])) | {category},
            key=str.casefold,
        ),
        "excluded_operations": list(
            learning.get("excluded_operations", [])
        ),
        "operation_categories": dict(
            learning.get("operation_categories", {})
        ),
        "period_trigger_settings": normalize_period_trigger_settings(
            learning.get("period_trigger_settings")
        ),
        "category_names": [
            name
            for name in learning.get("category_names", [])
            if name != category
        ],
        "category_hierarchy": {
            child: parent
            for child, parent in learning.get("category_hierarchy", {}).items()
            if child != category and parent != category
        },
    }
    updated["labels"] = {
        key: value
        for key, value in updated["labels"].items()
        if value != category
    }
    updated["merchants"] = {
        key: value
        for key, value in updated["merchants"].items()
        if value != category
    }
    updated["operation_categories"] = {
        key: value
        for key, value in updated["operation_categories"].items()
        if value != category
    }
    updated["categories_budgets"] = {
        key: value
        for key, value in learning.get("categories_budgets", {}).items()
        if key != category
    }
    return updated


def rename_category(
    learning: dict,
    old_name: str,
    new_name: str,
) -> dict:
    """Renomme une catégorie partout dans les apprentissages."""
    old_name = old_name.strip()
    new_name = new_name.strip()
    if not old_name or not new_name:
        raise ValueError("Les deux noms de catégorie sont obligatoires.")
    if old_name.casefold() == new_name.casefold():
        raise ValueError("Le nouveau nom est identique à l’ancien.")

    known = get_all_categories(learning)
    if any(name.casefold() == new_name.casefold() for name in known if name != old_name):
        raise ValueError(f"La catégorie « {new_name} » existe déjà.")

    updated = {
        "labels": {
            key: new_name if value == old_name else value
            for key, value in learning.get("labels", {}).items()
        },
        "merchants": {
            key: new_name if value == old_name else value
            for key, value in learning.get("merchants", {}).items()
        },
        "deleted_categories": [
            new_name if value == old_name else value
            for value in learning.get("deleted_categories", [])
        ],
        "excluded_operations": list(
            learning.get("excluded_operations", [])
        ),
        "operation_categories": {
            key: new_name if value == old_name else value
            for key, value in learning.get("operation_categories", {}).items()
        },
        "period_trigger_settings": normalize_period_trigger_settings(
            learning.get("period_trigger_settings")
        ),
        "category_names": sorted(
            {
                new_name if name == old_name else name
                for name in learning.get("category_names", [])
            },
            key=str.casefold,
        ),
        "category_hierarchy": {
            (
                new_name if child == old_name else child
            ): (
                new_name if parent == old_name else parent
            )
            for child, parent in learning.get("category_hierarchy", {}).items()
        },
        "categories_budgets": {
            new_name if key == old_name else key: value
            for key, value in learning.get("categories_budgets", {}).items()
        },
    }
    return updated


def pull_latest(project_root: Path) -> tuple[str, str]:
    """Met à jour la branche courante depuis origin."""
    branch_result = subprocess.run(
        ["git", "branch", "--show-current"],
        cwd=project_root,
        capture_output=True,
        text=True,
        timeout=10,
    )
    branch = branch_result.stdout.strip()
    if branch_result.returncode != 0 or not branch:
        return "error", branch_result.stderr.strip() or "Impossible de déterminer la branche."

    before_result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=project_root,
        capture_output=True,
        text=True,
        timeout=10,
    )
    before = before_result.stdout.strip()
    pull_result = subprocess.run(
        ["git", "pull", "--ff-only", "origin", branch],
        cwd=project_root,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if pull_result.returncode != 0:
        details = (pull_result.stderr or pull_result.stdout).strip()
        return "error", details or "La mise à jour Git a échoué."

    after_result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=project_root,
        capture_output=True,
        text=True,
        timeout=10,
    )
    after = after_result.stdout.strip()
    if before == after:
        return "current", "L’application est déjà à jour."
    return "updated", "Mise à jour téléchargée. Redémarrage…"


def categorize(
    label: str,
    supplied: str = "",
    learning: dict[str, dict[str, str]] | None = None,
    amount: float | None = None,
    date: datetime | None = None,
) -> str:
    learning = learning or load_learning()
    deleted_categories = {
        category.casefold()
        for category in learning.get("deleted_categories", [])
    }
    normalized = normalize_label(label)
    merchant = merchant_key(label)
    if date is not None and amount is not None:
        exclusion_key = operation_exclusion_key(date, amount, label)
        if exclusion_key in learning.get("excluded_operations", []):
            return UNKNOWN_CATEGORY
        category_key = operation_category_key(date, amount, label)
        if category_key in learning.get("operation_categories", {}):
            return learning["operation_categories"][category_key]

    # Une correction utilisateur a toujours priorité sur les règles automatiques.
    if normalized in learning["labels"] and learning["labels"][normalized].casefold() not in deleted_categories:
        return learning["labels"][normalized]
    if (
        merchant
        and merchant in learning["merchants"]
        and learning["merchants"][merchant].casefold() not in deleted_categories
    ):
        return learning["merchants"][merchant]

    lower = label.casefold()
    if is_supermarket_payment(label, amount):
        absolute_amount = abs(amount)
        lower_integer = int(absolute_amount)
        cents_above_integer = absolute_amount - lower_integer
        if 0 <= cents_above_integer <= 0.02 + 1e-9:
            return "Carburants"
        return "Alimentation"

    supplied = supplied.strip()
    if supplied.casefold() in deleted_categories:
        return UNKNOWN_CATEGORY
    if supplied and supplied.casefold() not in {"non catégorisé", "non categorise", "inconnu"}:
        return normalize_category(supplied)

    rules = (
        ("Logement", r"loyer|rent|immobilier|edf|électricité|gaz|eau|assurance habitation"),
        ("Alimentation", r"carrefour|leclerc|auchan|intermarche|super|marché|boulanger|restaurant|uber eats"),
        ("Transport", r"sncf|ratp|uber|bolt|essence|total|shell|station|parking|péage"),
        ("Santé", r"pharmacie|médecin|docteur|hopital|hôpital|dentiste|mutuelle"),
        ("Loisirs", r"cinéma|netflix|spotify|steam|concert|musee|musée|voyage"),
        ("Achats", r"amazon|fnac|ikea|zara|h&m|decathlon|boutique"),
        ("Abonnements", r"orange|sfr|bouygues|free|internet|mobile"),
        ("Banque", r"frais|commission|agios"),
    )
    for name, pattern in rules:
        if re.search(pattern, lower):
            return name
    return UNKNOWN_CATEGORY


def read_csv(path: Path, encoding: str = "utf-8-sig") -> tuple[list[str], list[dict[str, str]]]:
    """Lit un CSV avec détection automatique du séparateur."""
    with path.open("r", encoding=encoding, newline="") as stream:
        sample = stream.read(8192)
        stream.seek(0)
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        except csv.Error:
            dialect = csv.excel
        reader = csv.reader(stream, dialect=dialect)
        raw_headers = next(reader, None)
        if not raw_headers:
            raise ValueError("Impossible de trouver les en-têtes du CSV.")

        # Les exports bancaires peuvent contenir plusieurs colonnes de même nom.
        # On conserve la première telle quelle puis on numérote les suivantes.
        headers = []
        occurrences: dict[str, int] = {}
        for raw_header in raw_headers:
            header = raw_header.strip()
            occurrence = occurrences.get(header, 0) + 1
            occurrences[header] = occurrence
            headers.append(header if occurrence == 1 else f"{header} ({occurrence})")

        rows = []
        for values in reader:
            if not values or not any(value.strip() for value in values):
                continue
            values = values + [""] * (len(headers) - len(values))
            rows.append({
                header: (values[index] or "").strip()
                for index, header in enumerate(headers)
            })
        return headers, rows


ACCOUNT_SUFFIXES = {"626": "CC", "225": "PR"}
N26_HEADERS = {"booking date", "amount (eur)", "partner name", "payee"}
LABEL_PATTERNS = ("libellé suggéré", "libelle suggere", "label", "description",
                  "tiers", "libellé", "libelle", "partner name", "payee")


def detect_account(headers: list[str], row: dict[str, str], filename: str) -> str:
    """Compte d'origine : numéro de compte, sinon format N26, sinon nom du fichier."""
    for header in headers:
        lower = header.casefold()
        if "partner" in lower or not any(
            word in lower for word in ("num", "compte", "account", "iban")
        ):
            continue
        digits = re.sub(r"\D", "", row.get(header, ""))
        for suffix, name in ACCOUNT_SUFFIXES.items():
            if digits.endswith(suffix):
                return name
    if N26_HEADERS & {header.casefold() for header in headers}:
        return "N26"
    for suffix, name in ACCOUNT_SUFFIXES.items():
        if re.search(suffix + r"(?!\d)", filename):
            return name
    return "?"


def normalize_row(headers: list[str], row: dict[str, str], filename: str) -> None:
    """Ajoute des champs communs, quelles que soient les colonnes de la banque."""
    found = {
        "__date": ("date opération", "date op", "booking date", "date"),
        "__amount": ("montant", "amount (eur)", "amount", "somme", "solde"),
        "__category": ("catég", "categ", "category"),
    }
    for key, patterns in found.items():
        row[key] = row.get(detect_column(headers, patterns), "")
    row["__label"] = next(
        (row[column] for column in (
            detect_column(headers, (pattern,))
            for pattern in LABEL_PATTERNS + ("payment reference",)
        ) if column and row.get(column)),
        "",
    )
    row["__account"] = detect_account(headers, row, filename)
    row["__space"] = row["__internal"] = ""
    if row["__account"] == "N26":
        row["__space"] = row.get("Account Name", "")
        if "transfer" in row.get("Type", "").casefold() and not row.get("Partner Iban"):
            row["__internal"] = "1"


def mark_account_transfers(rows: list[dict]) -> None:
    """Virement d'un compte à l'autre : même montant opposé à 3 jours près."""
    def transfer(row):
        return re.search(r"\bvir|virement|transfer", f'{row["label"]} {row["type"]}', re.IGNORECASE)

    incoming = [r for r in rows if r["amount"] > 0 and not r["internal"] and transfer(r)]
    for out in sorted(rows, key=lambda r: r["date"]):
        if out["amount"] >= 0 or out["internal"] or not transfer(out):
            continue
        for received in incoming:
            if (not received["internal"] and received["account"] != out["account"]
                    and "?" not in (received["account"], out["account"])
                    and round(received["amount"] + out["amount"], 2) == 0
                    and abs((received["date"] - out["date"]).days) <= 3):
                out["internal"] = received["internal"] = True
                out["reason"] = received["reason"] = "automatique (paire)"
                out["partner"], received["partner"] = received, out
                break


def tag(row: dict) -> str:
    space = row.get("space", "")
    detail = f" · {space}" if space and space.casefold() != "compte courant" else ""
    if row.get("funded_by"):
        detail = f" · {row['funded_by']}"
    return f"[{row.get('account', '?')}{detail}] "


def duplicate_signature(row: dict[str, str]) -> tuple:
    """Même opération d'un export à l'autre : seul le libellé brut de la banque compte.

    Le libellé suggéré, la catégorie et le commentaire peuvent changer entre deux exports.
    """
    raw = next((value for header, value in row.items()
                if header.casefold() in ("libellé", "libelle") and value), "")
    date, amount = parse_date(row["__date"]), parse_amount(row["__amount"])
    return (
        date.date().isoformat() if date else row["__date"],
        f"{amount:.2f}" if amount is not None else row["__amount"],
        row["__account"], row["__space"],
        normalize_label(raw or row["__label"]),
        "" if raw else normalize_label(row.get("Payment Reference", "")),
    )


def has_clean_label(row: dict[str, str]) -> bool:
    """Vrai si la banque propose un libellé différent du libellé brut."""
    raw = next((value for header, value in row.items()
                if header.casefold() in ("libellé", "libelle")), "")
    return bool(raw) and normalize_label(row["__label"]) != normalize_label(raw)


def similar_names(first: str, second: str) -> bool:
    a, b = (re.sub(r"[^a-z0-9]", "", normalize_label(x)) for x in (first, second))
    return bool(a and b) and (a in b or b in a or SequenceMatcher(None, a, b).ratio() >= 0.6)


def card_key(row: dict) -> str:
    return f'{row["account"]}|{row["date"]:%Y-%m-%d}|{row["amount"]:.2f}|{row["label"]}'


def csv_line(row: dict) -> str:
    """Ligne d'origine du CSV N26, pour montrer ce qui a été réuni."""
    text = (f'{row["date"]:%d/%m} · {row["space"] or "Compte courant"} · '
            f'{row["label"]} · {euro(row["amount"])}')
    return text + (f' · « {row["reference"]} »' if row.get("reference") else "")


def link_envelope_payments(rows: list[dict], data: dict, learning: dict) -> None:
    """N26 : un transfert d'enveloppe avec référence est un achat, compté une seule fois.

    data["envelope_choices"] contient les choix manuels, prioritaires sur les règles.
    """
    main = "compte courant"
    choices = data.get("envelope_choices", {})
    transfers = [r for r in rows if r["account"] == "N26" and r["internal"]
                 and "transfer" in r["type"].casefold()]
    envelope_side = [r for r in transfers if r["space"].casefold() not in ("", main)
                     and r["label"].casefold() == main]
    used_mirrors, used_cards, pairs = set(), set(), []
    for line in sorted(envelope_side, key=lambda r: r["date"]):
        mirror = next((m for m in transfers if m["space"].casefold() in ("", main)
                       and id(m) not in used_mirrors and m["date"] == line["date"]
                       and m["label"].strip().casefold() == line["space"].strip().casefold()
                       and m["reference"] == line["reference"]
                       and abs(m["amount"] + line["amount"]) < 0.005), None)
        if mirror:
            used_mirrors.add(id(mirror))
            mirror["hidden"] = True
            mirror["reason"] = "autre ligne du même transfert"
        line["lines"] = [csv_line(r) for r in (line, mirror) if r]
        line["key"] = "|".join((f'{line["date"]:%Y-%m-%d}', f'{line["amount"]:.2f}',
                                line["space"], line["reference"]))
        line["envelope"] = True
        if line["amount"] < 0:
            pairs.append(line)
        else:
            line["route"] = f'Compte courant → {line["space"]}'

    cards = [r for r in rows if not r["internal"] and r["amount"] < 0]
    reference_of = {}
    # les choix manuels d'abord, pour que les règles ne reprennent pas leurs achats
    for line in sorted(pairs, key=lambda r: (r["key"] not in choices, r["date"])):
        choice = choices.get(line["key"], {})
        reference = line["reference"]
        meaningful = bool(reference) and normalize_label(reference) != normalize_label(line["space"])
        mode = choice.get("mode")
        matched = []
        if mode == "link":
            matched = [c for c in cards if card_key(c) in choice.get("cards", [])]
        elif not mode and meaningful:
            candidates = [c for c in cards if c["account"] == "N26" and id(c) not in used_cards
                          and "presentment" in c["type"].casefold()
                          and abs(c["amount"] - line["amount"]) < 0.005
                          and abs((c["date"] - line["date"]).days) <= 5]
            close = [c for c in candidates if similar_names(reference, c["label"])]
            if len(close) == 1:
                matched = close
            elif candidates:
                line["proposal"] = card_key(candidates[0])
                line["reason"] = (f'à confirmer : achat « {candidates[0]["label"]} » du '
                                  f'{candidates[0]["date"]:%d/%m} ?')
                line["route"] = f'{line["space"]} → Compte courant'
                line["label"] = reference
                continue
        if matched:
            for card in matched:
                used_cards.add(id(card))
                card["funded_by"] = line["space"]
                reference_of[id(card)] = reference
            line["label"] = reference or line["label"]
            line["reason"] = "rembourse l’achat " + ", ".join(c["label"] for c in matched)
            line["route"] = f'{line["space"]} → Compte courant'
        elif mode == "expense" or (not mode and meaningful):
            line["label"] = reference or f'Paiement {line["space"]}'
            line["internal"], line["reason"] = False, ""
            line["pending"] = mode != "expense"
            line["category"] = categorize(line["label"], "", learning, line["amount"], line["date"])
        else:
            line["route"] = f'{line["space"]} → Compte courant'
    for card in cards:
        if id(card) in reference_of and card["category"] == UNKNOWN_CATEGORY:
            reference = reference_of[id(card)]
            card["category"] = categorize(reference or card["label"], "", learning,
                                          card["amount"], card["date"])


def read_csv_directory(
    directory: Path,
    encoding: str = "utf-8-sig",
) -> tuple[list[str], list[dict[str, str]], list[str], int]:
    """Lit tous les CSV directs d'un dossier et conserve les erreurs."""
    if not directory.is_dir():
        raise ValueError(f"Le dossier n’existe pas : {directory}")

    csv_paths = sorted(
        (
            path
            for path in directory.iterdir()
            if path.is_file() and path.suffix.casefold() == ".csv"
        ),
        key=lambda path: path.name.casefold(),
    )
    if not csv_paths:
        raise ValueError(f"Aucun fichier CSV trouvé dans : {directory}")

    headers: list[str] = []
    rows: list[dict[str, str]] = []
    errors: list[str] = []
    seen_signatures: dict[tuple, int] = {}  # signature -> position dans rows
    duplicate_count = 0
    for csv_path in csv_paths:
        try:
            file_headers, file_rows = read_csv(csv_path, encoding)
        except (OSError, UnicodeError, csv.Error, ValueError) as exc:
            errors.append(f"{csv_path.name} : {exc}")
            continue
        if not file_rows:
            errors.append(f"{csv_path.name} : aucune opération trouvée")
            continue
        for row in file_rows:
            normalize_row(file_headers, row, csv_path.name)
            signature = duplicate_signature(row)
            if signature in seen_signatures:
                duplicate_count += 1
                position = seen_signatures[signature]
                if has_clean_label(row) and not has_clean_label(rows[position]):
                    rows[position] = row
                continue
            seen_signatures[signature] = len(rows)
            rows.append(row)
        for header in file_headers:
            if header not in headers:
                headers.append(header)

    if not rows:
        details = "\n".join(errors)
        raise ValueError(f"Aucune opération valide n’a pu être lue.\n{details}")
    return headers, rows, errors, duplicate_count


def operation_signature(
    row: dict[str, str],
    headers: list[str],
) -> tuple[str, ...]:
    """Identifie une opération sans tenir compte du solde de compte."""
    date_key = detect_column(headers, ("date opération", "date op", "date"))
    amount_key = detect_column(
        headers,
        ("montant", "amount", "somme", "solde", "valeur"),
    )
    label_key = detect_column(
        headers,
        ("libellé suggéré", "libelle suggere", "label", "description", "tiers", "libellé", "libelle"),
    )
    raw_label_key = detect_column(headers, ("libellé", "libelle"))
    account_key = detect_column(
        headers,
        ("numéro compte", "numero compte", "account"),
    )
    comment_key = detect_column(headers, ("commentaire", "comment"))

    date = parse_date(row.get(date_key, ""))
    amount = parse_amount(row.get(amount_key, ""))
    return (
        date.isoformat() if date else row.get(date_key, "").strip().casefold(),
        f"{amount:.2f}" if amount is not None else row.get(amount_key, "").strip().casefold(),
        normalize_label(row.get(label_key, "")),
        normalize_label(row.get(raw_label_key, "")),
        normalize_label(row.get(account_key, "")),
        normalize_label(row.get(comment_key, "")),
    )


def euro(value: float) -> str:
    sign = "-" if value < 0 else ""
    absolute = f"{abs(value):,.2f}".replace(",", " ").replace(".", ",")
    return f"{sign}{absolute} €"


def build_report(
    rows: list[dict],
    period_key: str,
    hierarchy: dict[str, str] | None = None,
    categories_budgets: dict[str, float] | None = None,
) -> str:
    """Construit un rapport HTML autonome."""
    categories_budgets = categories_budgets or {}
    month_rows = [row for row in rows if row.get("period") == period_key]
    expenses = sum(-row["amount"] for row in month_rows if row["amount"] < 0)
    income = sum(row["amount"] for row in month_rows if row["amount"] > 0)
    balance = income - expenses
    categories = defaultdict(float)
    income_categories = defaultdict(float)
    for row in month_rows:
        if row["amount"] < 0:
            categories[row["category"]] += -row["amount"]
        elif row["amount"] > 0 and row["category"] != "Revenus":
            categories[row["category"]] -= row["amount"]
    hierarchy = hierarchy or {
        row["category"]: row["parent"]
        for row in rows
        if row.get("parent")
    }
    for row in month_rows:
        if row["amount"] > 0 and root_category(row["category"], hierarchy) == "Revenus":
            income_categories[row["category"]] += row["amount"]
    category_rows = ""
    display_categories = [
        entry
        for entry in category_display_entries(categories, hierarchy)
        if root_category(entry[0], hierarchy) != "Revenus"
    ]
    max_category = max(
        (abs(value) for _, value, _ in display_categories),
        default=1,
    )
    for name, value, depth in display_categories:
        width = abs(value) / max_category * 100
        positive = value < 0
        category_rows += (
            f'<div class="bar-row"><span style="padding-left:{depth * 18}px">'
            f'{html.escape(name)}</span>'
            f'<div class="track"><i class="{"positive" if positive else "negative"}" '
            f'style="width:{width:.1f}%"></i></div>'
            f'<b class="{"positive" if positive else "negative"}">'
            f'{euro(abs(value)) if positive else euro(value)}</b></div>'
        )

    income_pie = pie_chart_html(
        "Répartition des revenus",
        dict(income_categories),
        positive=True,
    )
    expense_pie = pie_chart_html(
        "Dépenses par catégorie de rang 1",
        rank_one_totals(categories, hierarchy),
        show_details=False,
        interactive=True,
    )

    budget_html = ""
    if categories_budgets:
        budget_categories_html = []
        all_child_categories = set(hierarchy.keys()) if hierarchy else set()
        parents_with_budget = {
            parent for child, parent in hierarchy.items()
            if parent in categories_budgets and categories_budgets[parent] > 0
        }
        for cat in sorted(categories_budgets.keys(), key=str.casefold):
            if cat in all_child_categories:
                parent = hierarchy.get(cat)
                if parent and parent in parents_with_budget:
                    continue
            budget = categories_budgets[cat]
            spent = abs(categories.get(cat, 0))
            if budget > 0:
                percentage = (spent / budget) * 100
                if percentage < 100:
                    bar_class = "budget-bar-yellow"
                elif percentage == 100:
                    bar_class = "budget-bar-green"
                else:
                    bar_class = "budget-bar-red"
                budget_categories_html.append(
                    f'<div class="budget-category"><span class="budget-label">{html.escape(cat)}: Budget: {euro(budget)} | Dépensé: {euro(spent)} | {percentage:.0f}%</span>'
                    f'<div class="budget-bar-track"><div class="budget-bar-fill {bar_class}" '
                    f'style="width:{percentage:.1f}%">{percentage:.0f}%</div></div></div>'
                )
                children = [child for child, parent in hierarchy.items() if parent == cat]
                children_html = []
                for child in sorted(children, key=str.casefold):
                    if child not in categories_budgets:
                        continue
                    child_budget_val = categories_budgets[child]
                    child_spent = abs(categories.get(child, 0))
                    child_percentage = (child_spent / child_budget_val) * 100
                    if child_percentage < 100:
                        child_bar_class = "budget-bar-yellow"
                    elif child_percentage == 100:
                        child_bar_class = "budget-bar-green"
                    else:
                        child_bar_class = "budget-bar-red"
                    children_html.append(
                        f'<div class="budget-category"><span class="budget-label">{html.escape(child)}: Budget: {euro(child_budget_val)} | Dépensé: {euro(child_spent)} | {child_percentage:.0f}%</span>'
                        f'<div class="budget-bar-track"><div class="budget-bar-fill {child_bar_class}" '
                        f'style="width:{child_percentage:.1f}%">{child_percentage:.0f}%</div></div></div>'
                    )
                if children_html:
                    budget_categories_html.append(f'<div class="budget-children">{"".join(children_html)}</div>')
        if budget_categories_html:
            budget_html = f'<div class="card"><h2>Budgets par catégorie</h2><div class="budget-section">{"".join(budget_categories_html)}</div></div>'

    operation_rows = ""
    for row in sorted(month_rows, key=lambda item: item["date"], reverse=True):
        operation_rows += (
            "<tr>"
            f'<td>{row["date"].strftime("%d/%m/%Y")}</td>'
            f'<td>{html.escape(row["label"])}</td>'
            f'<td>{html.escape(row["category"])}</td>'
            f'<td class="{"negative" if row["amount"] < 0 else "positive"}">{euro(row["amount"])}</td>'
            "</tr>"
        )

    income_rows = ""
    for row in sorted(
        (row for row in month_rows if row["amount"] > 0),
        key=lambda item: item["date"],
        reverse=True,
    ):
        income_rows += (
            "<tr>"
            f'<td>{row["date"].strftime("%d/%m/%Y")}</td>'
            f'<td>{html.escape(row["label"])}</td>'
            f'<td>{html.escape(row["category"])}</td>'
            f'<td class="positive">{euro(row["amount"])}</td>'
            "</tr>"
        )

    period = next(
        (row for row in rows if row.get("period") == period_key),
        None,
    )
    if period is None:
        raise ValueError("Période introuvable.")
    period_label = (
        f'{period["period_start"].strftime("%d/%m/%Y")} → '
        f'{(period["period_end"] - timedelta(days=1)).strftime("%d/%m/%Y")}'
    )

    return f"""<!doctype html>
<html lang="fr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Budget — {period_label}</title>
<style>
body{{margin:0;background:#eff4f1;color:#16231d;font:15px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}}
main{{max-width:1080px;margin:auto;padding:32px 20px}}
h1{{font-size:42px;margin:5px 0 28px}}h2{{margin-top:0}}
.eyebrow{{color:#1f7a54;text-transform:uppercase;letter-spacing:.12em;font-weight:bold;font-size:12px}}
.kpis{{display:grid;grid-template-columns:repeat(3,1fr);gap:14px;margin-bottom:14px}}
.card{{background:white;border:1px solid #d9e2dc;border-radius:18px;padding:20px;margin-bottom:14px}}
.chart-grid{{display:grid;grid-template-columns:1fr;gap:14px;margin-bottom:14px}}
.chart-card{{background:white;border:1px solid #d9e2dc;border-radius:18px;padding:20px}}
.pie-layout{{display:flex;align-items:center;gap:20px;min-height:220px}}
.pie{{width:180px;height:180px;border-radius:50%;flex:none}}
.legend{{flex:1}}.legend-row{{display:grid;grid-template-columns:14px 1fr auto;gap:8px;align-items:center;margin:9px 0}}
.legend-row input{{margin:0}}.legend-row input:checked{{accent-color:#c44d50}}
.legend-row i{{width:12px;height:12px;border-radius:3px}}.legend-row b{{font-size:13px}}
.chart-card[data-pie-card="income-pie"] .pie-layout{{justify-content:space-between}}
 .budget-section{{margin-bottom:14px}}
 .budget-category{{margin:8px 0}}
 .budget-label{{display:block;margin-bottom:4px;font-weight:bold}}
 .budget-bar-track{{height:24px;background:#f0f0f0;border-radius:12px;overflow:hidden}}
 .budget-bar-fill{{height:100%;display:flex;align-items:center;justify-content:center;color:black;font-weight:bold;font-size:12px;border-radius:12px}}
 .budget-bar-yellow{{background:#ffd700}}.budget-bar-green{{background:#4CAF50}}.budget-bar-red{{background:#f44336}}
 .budget-children{{margin-left:24px}}
 .chart-card[data-pie-card="income-pie"] .legend{{flex:0 1 auto;width:auto;max-width:none}}
.chart-card[data-pie-card="income-pie"] .legend-row{{grid-template-columns:14px auto auto;gap:8px;width:max-content;margin-left:0}}
.chart-card[data-pie-card="income-pie"] .legend-row span{{white-space:nowrap}}
.chart-card[data-pie-card="income-pie"] .legend-row b{{white-space:nowrap;font-variant-numeric:tabular-nums}}
.chart-card[data-pie-card="expense-pie"] .pie-layout{{justify-content:space-between}}
.chart-card[data-pie-card="expense-pie"] .legend{{flex:0 1 auto;width:auto;max-width:none}}
.chart-card[data-pie-card="expense-pie"] .legend-row{{grid-template-columns:14px 14px auto auto;gap:8px;width:max-content;margin-left:0}}
.chart-card[data-pie-card="expense-pie"] .legend-row span{{text-align:left;white-space:nowrap}}
.chart-card[data-pie-card="expense-pie"] .legend-row b{{white-space:nowrap;font-variant-numeric:tabular-nums}}
.kpi span{{color:#627068;font-size:12px;text-transform:uppercase}}.kpi b{{display:block;font-size:30px;margin-top:5px}}
.positive{{color:#1f7a54}}.negative{{color:#c44d50}}
.bar-row{{display:grid;grid-template-columns:120px 1fr 90px;gap:10px;align-items:center;margin:12px 0}}
.track{{height:14px;background:#edf1ef;border-radius:99px;overflow:hidden}}.track i{{display:block;height:100%;background:#c44d50;border-radius:99px}}
.track i.positive{{background:#1f7a54}}.track i.negative{{background:#c44d50}}
.progress{{height:10px;background:#edf1ef;border-radius:99px;overflow:hidden}}.progress i{{display:block;height:100%;background:#1f7a54}}
table{{width:100%;border-collapse:collapse}}th,td{{text-align:left;padding:10px;border-bottom:1px solid #d9e2dc}}th{{color:#627068;font-size:12px;text-transform:uppercase}}td:last-child{{text-align:right}}
@media(max-width:700px){{.kpis{{grid-template-columns:1fr}}.chart-grid{{grid-template-columns:1fr}}.pie-layout{{flex-direction:column}}.bar-row{{grid-template-columns:90px 1fr 80px}}h1{{font-size:32px}}}}
</style>
<script>
function updateExpensePie(pie) {{
  const data = JSON.parse(pie.dataset.values);
  const card = pie.closest("[data-pie-card]");
  const active = data.filter(item =>
    card.querySelector(`input[data-name="${{CSS.escape(item.name)}}"]`)?.checked
  );
  const total = active.reduce((sum,item) => sum + item.value,0);
  const colors = ["#c44d50","#4f78b5","#cf8b24","#8067b7","#2a9d8f","#e76f51","#6c757d"];
  let cursor = 0;
  const stops = [];
  active.forEach((item,index) => {{
    const next = cursor + item.value / total * 100;
    stops.push(`${{colors[index % colors.length]}} ${{cursor.toFixed(2)}}% ${{next.toFixed(2)}}%`);
    cursor = next;
  }});
  pie.style.background = total ? `conic-gradient(${{stops.join(",")}})` : "#edf1ef";
  card.querySelectorAll(".legend-row").forEach(row => {{
    const input = row.querySelector("input");
    const item = active.find(entry => entry.name === input?.dataset.name);
    row.hidden = !item;
  }});
}}
document.addEventListener("change", event => {{
  if (event.target.matches('input[data-pie="expense-pie"]')) {{
    updateExpensePie(document.querySelector('.pie[data-pie="expense-pie"]'));
  }}
}});
</script>
</head><body><main>
<div class="eyebrow">Période budgétaire locale</div><h1>{period_label}</h1>
<div class="kpis">
<div class="card kpi"><span>Revenus</span><b class="positive">{euro(income)}</b></div>
<div class="card kpi"><span>Dépenses</span><b class="negative">{euro(expenses)}</b></div>
<div class="card kpi"><span>Solde</span><b class="{'positive' if balance >= 0 else 'negative'}">{euro(balance)}</b></div>
 </div>
 <div class="chart-grid">{income_pie}{expense_pie}</div>
 {budget_html}
 <div class="card"><h2>Dépenses par catégorie</h2>{category_rows or "<p>Aucune dépense.</p>"}</div>
<div class="card"><h2>Revenus détaillés</h2><table><thead><tr><th>Date</th><th>Libellé</th><th>Catégorie</th><th>Montant</th></tr></thead>
<tbody>{income_rows or '<tr><td colspan="4">Aucun revenu pour cette période.</td></tr>'}</tbody></table></div>
<div class="card"><h2>Opérations</h2><table><thead><tr><th>Date</th><th>Libellé</th><th>Catégorie</th><th>Montant</th></tr></thead>
<tbody>{operation_rows}</tbody></table></div>
</main></body></html>"""


DASHBOARD_FILE = Path(__file__).with_name("tableau_de_bord.json")
# (nom affiché, groupe, section, autres noms de catégorie, motif sur le libellé)
DASHBOARD_ITEMS = [
    ("Loyer", "obligatoire", "regulier", [], r"\bloyer\b"),
    ("Assurance (Habitation + 2 voitures)", "obligatoire", "regulier", ["Assurance"], ""),
    ("Eau", "obligatoire", "regulier", [], ""),
    ("Electricité", "obligatoire", "regulier", ["Électricité"], r"\bedf\b"),
    ("Alimentation", "obligatoire", "consomme", ["Courses"], ""),
    ("Essence", "obligatoire", "consomme", ["Carburants"], ""),
    ("Santé (lunettes + médecin + pharmacie)", "obligatoire", "autres", ["Santé"], ""),
    ("Abonnement téléphone et internet", "obligatoire", "regulier", ["Téléphone et internet"], ""),
    ("Entretien voiture", "obligatoire", "autres", [], ""),
    ("Investissement Bourse", "preferable", "regulier", ["Bourse"], ""),
    ("Epargne de précaution", "preferable", "regulier", ["Épargne de précaution"], ""),
    ("Ecole Eva", "preferable", "consomme", ["École Eva"], ""),
    ("Ecole Lucas", "preferable", "autres", ["École Lucas"], ""),
    ("Soins (coiffeur, complément alimentaire, shampoing…)", "preferable", "autres", ["Soins"], ""),
    ("Habits (obligatoire + enfants)", "preferable", "autres", ["Habits"], ""),
    ("Cadeaux anniversaire et Noel", "preferable", "autres", ["Cadeaux"], ""),
    ("Voyage", "plaisir", "regulier", ["Voyages"], ""),
    ("Sorties et restaurants", "plaisir", "autres", ["Restaurants"], ""),
    ("Dépenses du quotidien (jouets, petit plaisir…)", "plaisir", "consomme", ["Dépenses du quotidien"], ""),
    ("Argent de poche", "plaisir", "regulier", [], ""),
    ("Maison (meuble, déco, brico, jardin…)", "plaisir", "autres", ["Maison"], ""),
    ("Abonnement Netflix", "plaisir", "regulier", ["Netflix"], r"\bnetflix\b"),
    ("Sport et loisirs", "plaisir", "autres", [], ""),
]


def load_dashboard_config() -> list[dict]:
    """Réglages du tableau de bord (fichier modifiable à la main)."""
    if not DASHBOARD_FILE.exists():
        items = [
            {"nom": n, "groupe": g, "section": s, "categories": [n, *c], "motif": m,
             **({"debut": "2027-01", "solde_initial": 0} if s == "autres" else {})}
            for n, g, s, c, m in DASHBOARD_ITEMS
        ]
        DASHBOARD_FILE.write_text(
            json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    return json.loads(DASHBOARD_FILE.read_text(encoding="utf-8"))


def first_word(name: str) -> str:
    return re.split(r"\W+", name.casefold().strip())[0]


GROUP_ORDER = {"obligatoire": 0, "preferable": 1, "plaisir": 2}


def compact_html(regular, current) -> str:
    """Paiements réguliers en tuiles fines sur deux colonnes."""
    remaining, segments, tiles = 0, "", ""
    for _, name, used, budget, _, _ in regular:
        remaining += max(budget - used, 0)
        partial = budget and 0 < used < budget - 0.005
        share = min(used / budget, 1) * 100 if partial else (100 if used else 0)
        state = "partial" if partial else "paid" if used else ""
        mark = "◐" if partial else "✓" if used else "○"
        if partial:
            amount = f"{euro(used)} / {euro(budget)}"
        else:
            amount = euro(used) if used else euro(budget) if budget else "—"
        segments += f'<i style="--part:{share:.0f}%"></i>'
        tiles += (f'<div class="thin {state}" style="--part:{share:.0f}%">'
                  f'<span>{mark} {name}</span><strong>{amount}</strong></div>')
    label = "Reste à venir" if current else "Reste non payé"
    return (f'<p>{label} : {euro(remaining)}</p><div class="seg part">{segments}</div>'
            f'<div class="compact">{tiles}</div>')


def payments_detail(regular) -> str:
    detail = ""
    for _, name, used, _, _, rows in regular:
        detail += f'<div class="line head"><span>{name}</span><span>{euro(used)}</span></div>'
        for row in sorted(rows, key=lambda r: r["date"]):
            detail += (f'<div class="line op"><span>{row["date"]:%d/%m} · '
                       f'{html.escape(tag(row) + row["label"])}</span>'
                       f'<span>{euro(-row["amount"])}</span></div>')
        if not rows:
            detail += "<p>Aucune opération.</p>"
    return ('<details><summary><span class="show">Voir le détail des opérations</span>'
                     '<span class="hide">Masquer le détail</span></summary>'
                     f'{detail}</details>')


SUB_COLORS = ("#d99a2b", "#3b7dd8", "#b0528f", "#7a5c3e", "#2aa7b8", "#7f77dd", "#c2482b", "#8a9a2f")


def split_by_subcategory(rows, item, hierarchy) -> list[tuple[str, list]]:
    """Catégorie principale d'abord, puis chaque sous-catégorie directe."""
    wanted = {c.casefold() for c in item["categories"]}
    groups = defaultdict(list)
    for row in rows:
        category, chain = row["category"], []
        while category and category not in chain:
            chain.append(category)
            category = hierarchy.get(category)
        top = max((i for i, c in enumerate(chain) if c.casefold() in wanted), default=0)
        groups[chain[top - 1] if top else ""].append(row)
    return sorted(groups.items(), key=lambda g: g[0].casefold())


def rings_html(consumed, hierarchy) -> str:
    """Budget consommé en anneaux, découpés par sous-catégorie s'il y en a."""
    with_budget = [c for c in consumed if c[2]]
    head = (f'<p>{euro(sum(c[1] for c in with_budget))} sur '
            f'{euro(sum(c[2] for c in with_budget))}</p>')
    plain, legends, detail = "", "", ""
    for name, used, budget, target, rows, item in consumed:
        groups = split_by_subcategory(rows, item, hierarchy)
        split = any(sub for sub, _ in groups)
        main = "Courses" if item["nom"] == "Alimentation" else "Catégorie principale"
        ratio = used / budget if budget else 0
        over = ratio > 1
        if not budget:
            value, caption = used, "dépensés"
        else:
            value, caption = abs(budget - used), "de trop" if over else "restants"
        scale = max(budget, used) or 1
        color = "#c2482b" if over else "#ba7517" if ratio > 0.8 else "#1d9e75"
        arcs, legend, offset, position = "", "", 0.0, 0
        detail += f'<div class="line head"><span>{name}</span><span>{euro(used)}</span></div>'
        for sub, lines in groups:
            amount = -sum(r["amount"] for r in lines)
            if split:
                color = SUB_COLORS[position % len(SUB_COLORS)] if sub else "#1d9e75"
                position += bool(sub)
                label = html.escape(sub or main)
                legend += (f'<div class="line"><span><b class="key" style="background:{color}"></b>{label}</span>'
                           f'<span>{euro(amount)} · {amount / used * 100:.0f} %</span></div>')
                detail += f'<div class="line op"><strong>{label}</strong><strong>{euro(amount)}</strong></div>'
            part = amount / scale * 1000
            arcs += (f'<circle cx="60" cy="60" r="52" fill="none" stroke="{color}" stroke-width="10" '
                     f'pathLength="1000" stroke-dasharray="{part:.1f} 1000" stroke-dashoffset="{-offset:.1f}" '
                     'transform="rotate(-90 60 60)"/>')
            offset += part
            for row in sorted(lines, key=lambda r: r["date"]):
                detail += (f'<div class="line op"><span>{row["date"]:%d/%m} · '
                           f'{html.escape(tag(row) + row["label"])}</span>'
                           f'<span>{euro(-row["amount"])}</span></div>')
        if not rows:
            detail += "<p>Aucune opération.</p>"
        info = ""
        if split:
            key = f"legende{len(legends)}"
            info = (f'<button class="info" title="Détail des sous-catégories" aria-expanded="false" '
                    f'onclick="var e=document.getElementById(\'{key}\');e.hidden=!e.hidden;'
                    'this.setAttribute(\'aria-expanded\',!e.hidden)">i</button>')
            legends += f'<div id="{key}" class="legend" hidden><strong>{name}</strong>{legend}</div>'
        plain += (
            '<div><svg width="120" height="120" viewBox="0 0 120 120">'
            '<circle cx="60" cy="60" r="52" fill="none" stroke="var(--line)" stroke-width="10"/>'
            f'{arcs}<text x="60" y="60" text-anchor="middle" font-size="15" font-weight="600"'
            f'{" class=alert" if over else ""}>{euro(value)}</text>'
            f'<text x="60" y="76" text-anchor="middle" font-size="10">{caption}</text></svg>'
            f'<div>{name}{info}</div><small>{euro(used)} / {target}</small></div>')
    return (head + f'<div class="rings"><div class="grid">{plain}</div></div>{legends}'
            '<details><summary><span class="show">Voir le détail des opérations</span>'
            f'<span class="hide">Masquer le détail</span></summary>{detail}</details>')


def balances_html(balances, current) -> str:
    """Partie « Soldes » : les mêmes chiffres que dans l'application."""
    groups = {name: group for name, group, *_ in DASHBOARD_ITEMS}
    by_word = {first_word(name): group for name, group, *_ in DASHBOARD_ITEMS}
    parts = ""
    for account, title in (("N26", "Enveloppes N26"), ("PR", "Provisions PR"),
                           ("Épargne", "Épargne")):
        posts = [p for p in balances["posts"] if p["compte"] == account]
        if not posts:
            continue
        posts.sort(key=lambda p: GROUP_ORDER.get(
            groups.get(p["nom"]) or by_word.get(first_word(p["nom"]), ""), 3))
        total = sum(p["reste"] for p in posts)
        parts += f'<div class="line head"><span>{title}</span><span>{euro(total)}</span></div>'
        for post in posts:
            group = groups.get(post["nom"]) or by_word.get(first_word(post["nom"]), "")
            color = "neg" if round(post["reste"], 2) < 0 else ""
            parts += (
                f'<div class="line"><span><em class="{group}"></em>{html.escape(post["nom"])}</span>'
                f'<span class="{color}">{euro(post["reste"])}</span></div>'
                f'<div class="sub">entré {euro(post["entre"])} · dépensé {euro(post["paye"])}</div>')
        if account == "PR" and current and balances["balance"] is not None:
            rest = balances["balance"] - total
            color = "neg" if round(rest, 2) < 0 else ""
            parts += (f'<div class="line"><span>Non réparti (solde PR {euro(balances["balance"])})</span>'
                      f'<span class="{color}">{euro(rest)}</span></div>')
    return parts


def build_dashboard(rows, period_key, hierarchy, budgets, items, current, balances) -> str:
    """Tableau de bord du mois : paiements, budgets et provisions."""
    month = [row for row in rows if row.get("period") == period_key]
    start = month[0]["period_start"]
    reference = start + timedelta(days=15)  # tombe toujours dans le bon mois
    names = ("janvier février mars avril mai juin juillet août "
             "septembre octobre novembre décembre").split()
    title = f"{names[reference.month - 1]} {reference.year}"
    last = max(row["date"] for row in month)

    def item_of(row):
        """Poste d'une opération : un seul, pour ne rien compter deux fois."""
        category, chain = row["category"], []
        while category and category.casefold() not in chain:
            chain.append(category.casefold())
            category = hierarchy.get(category)
        for level in chain:
            for index, item in enumerate(items):
                if level in [c.casefold() for c in item["categories"]]:
                    return index
        for index, item in enumerate(items):
            if item["motif"] and re.search(item["motif"], row["label"], re.IGNORECASE):
                return index
        return None

    paid, before = defaultdict(float), defaultdict(float)
    operations = defaultdict(list)
    for row in rows:
        if row["amount"] >= 0:
            continue
        index = item_of(row)
        if row.get("internal"):
            index = next((i for i, item in enumerate(items)
                          if item["section"] == "regulier" and (
                              i == index or re.search(
                              r"(?<!\w)" + re.escape(item["nom"]) + r"(?!\w)",
                              row["label"], re.IGNORECASE))), None)
        if index is None:
            continue
        if row.get("period") == period_key:
            paid[index] -= row["amount"]
            operations[index].append(row)
        elif "period_start" in row and row["period_start"] < start:
            shifted = row["period_start"] + timedelta(days=15)
            if f"{shifted:%Y-%m}" >= items[index].get("debut", "9999"):
                before[index] -= row["amount"]

    wanted = {k.casefold(): v for k, v in budgets.items()}
    sections = {"regulier": "", "consomme": "", "autres": ""}
    regular, consumed = [], []
    for index, item in sorted(enumerate(items),
                              key=lambda e: GROUP_ORDER.get(e[1]["groupe"], 3)):
        budget = next((wanted[c.casefold()] for c in item["categories"]
                       if c.casefold() in wanted), 0)
        used, section = paid[index], item["section"]
        name = f'<em class="{item["groupe"]}"></em>{html.escape(item["nom"])}'
        target = euro(budget) if budget else "budget à définir"
        if section == "regulier":
            regular.append((item, name, used, budget, target, operations[index]))
        elif section == "consomme":
            consumed.append((name, used, budget, target, operations[index], item))
        elif used or any(p["compte"] == "PR" and p["nom"] == item["nom"] and p["paye"]
                         for p in balances["posts"]):
            linked = [p for p in balances["posts"]
                      if (p["compte"] == "PR" and p["nom"] == item["nom"])
                      or (p["compte"] == "N26" and first_word(p["nom"]) == first_word(item["nom"]))]
            outside = 0
            if any(p["compte"] == "PR" for p in linked):
                from_pr = sum(p["paye"] for p in linked)
                used, outside = from_pr, max(used - from_pr, 0)
            amount = euro(used)
            if linked:
                amount += f' / {euro(sum(p["debut"] + p["entre"] for p in linked))}'
            if round(outside, 2) > 0:
                amount += f" (+ {euro(outside)} hors PR)"
            sections[section] += f'<div class="line"><span>{name}</span><span>{amount}</span></div>'

    regular.sort(key=lambda r: GROUP_ORDER.get(r[0]["groupe"], 3))
    consumed.sort(key=lambda c: GROUP_ORDER.get(c[5]["groupe"], 3))
    sections["regulier"] = compact_html(regular, current) + payments_detail(regular)
    sections["consomme"] = rings_html(consumed, hierarchy)
    unknown = sum(row["category"] == UNKNOWN_CATEGORY and not row.get("internal")
                  for row in month)
    others = sections["autres"] or "<p>Aucune opération ce mois.</p>"
    return f"""<!doctype html>
<html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Tableau de bord : {title}</title>
<style>
:root{{color-scheme:light dark;--bg:#f0eee6;--card:#faf9f5;--text:#3d3929;--soft:#73705f;--line:#e3dfd3;--paid:#e4eee3}}
@media (prefers-color-scheme:dark){{:root{{--bg:#262624;--card:#30302e;--text:#f0eee6;--soft:#b0ada0;--line:#46453f;--paid:#2c3b30}}}}
body{{margin:0 auto;max-width:680px;padding:20px;background:var(--bg);color:var(--text);font:14px system-ui,sans-serif}}
section{{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px 16px;margin-bottom:12px}}
h1,h2{{font-size:16px;margin:0 0 8px}}p{{color:var(--soft);margin:4px 0}}
.line{{display:flex;justify-content:space-between;gap:10px;line-height:2}}
.line span:last-child{{white-space:nowrap}}
em{{display:inline-block;width:8px;height:8px;border-radius:50%;margin:0 7px 0 3px}}
.obligatoire{{background:#d85a30}}.preferable{{background:#7f77dd}}.plaisir{{background:#1d9e75}}
.track{{height:8px;border-radius:4px;background:var(--line);margin:2px 0 12px}}
.track b{{display:block;height:100%;border-radius:4px}}
.head{{font-weight:600;margin-top:10px;border-bottom:1px solid var(--line)}}
.sub{{color:var(--soft);font-size:12px;margin:-6px 0 4px 18px}}.neg{{color:#d85a30;font-weight:600}}
h1{{font-family:Georgia,serif;font-size:20px}}
.seg{{display:flex;gap:3px;margin:6px 0 10px}}.seg i{{flex:1;height:6px;border-radius:3px;background:var(--line)}}.seg i.y{{background:#1d9e75}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:8px;margin-bottom:8px}}
small{{color:var(--soft)}}
.rings{{text-align:center}}.rings svg{{display:block;margin:4px auto}}.rings text{{fill:var(--text)}}
summary{{cursor:pointer;color:var(--soft);font-size:12px;list-style:none;text-align:right;text-decoration:underline}}
summary::-webkit-details-marker{{display:none}}
.hide,details[open] .show{{display:none}}details[open] .hide{{display:inline}}
.op{{font-size:12px;color:var(--soft);line-height:1.8;overflow-wrap:anywhere}}
.legend{{border-top:1px solid var(--line);margin:4px 0 10px;padding-top:8px}}
.info{{width:18px;height:18px;margin-left:6px;padding:0;border-radius:50%;border:1px solid var(--soft);background:none;color:var(--soft);font:italic 12px Georgia,serif;cursor:pointer}}
.info[aria-expanded=true]{{background:var(--text);color:var(--card)}}
.key{{display:inline-block;width:12px;height:12px;border-radius:3px;margin-right:8px}}
.rings text.alert{{fill:#c2482b}}
.compact{{columns:2 250px;column-gap:6px}}
.thin{{break-inside:avoid;margin-bottom:6px;display:flex;justify-content:space-between;align-items:center;gap:8px;padding:6px 10px;border:1px dashed var(--soft);border-radius:8px}}
.thin strong{{white-space:nowrap}}.thin.paid{{border:1px solid #1d9e75;background:var(--paid)}}
.thin.partial{{border:1px solid #1d9e75;background:linear-gradient(90deg,var(--paid) var(--part),transparent var(--part))}}
.seg.part i{{background:linear-gradient(90deg,#1d9e75 var(--part),var(--line) var(--part))}}
.ok{{background:#1d9e75}}.near{{background:#ba7517}}.over{{background:#d85a30}}
</style></head><body>
<section><h1>Mois de {title}</h1>
<p>Depuis le {start:%d/%m/%Y}. Données jusqu’au {last:%d/%m/%Y}. Opérations non classées : {unknown}.</p>
<p><em class="obligatoire"></em>Obligatoire <em class="preferable"></em>Préférable <em class="plaisir"></em>Plaisir</p></section>
<section><h2>Budget consommé</h2>{sections["consomme"]}</section>
<section><h2>Paiements réguliers</h2>{sections["regulier"]}</section>
<section><h2>Autres opérations</h2><p>Payé ce mois / provision disponible</p>{others}</section>
<section><h2>Provisions, Enveloppes et Epargnes</h2>{balances_html(balances, current)}</section>
</body></html>"""


BALANCE_FILE = Path(__file__).with_name("soldes.json")
PR_POSTS = [("Entretien voiture", []), ("Santé (lunettes + médecin + pharmacie)", ["Santé"]),
            ("Soins (coiffeur, complément alimentaire, shampoing…)", ["Soins"]),
            ("Cadeaux anniversaire et Noel", ["Cadeaux"]), ("Sport et loisirs", [])]
SAVING_POSTS = [("Assurance (Habitation + 2 voitures)", ["Assurance"]),
                ("Epargne de précaution", ["Épargne de précaution"]),
                ("Investissement Bourse", ["Bourse"]), ("Voyage", ["Voyages"])]


def load_balance_config(default_date: str) -> dict:
    if BALANCE_FILE.exists():
        return json.loads(BALANCE_FILE.read_text(encoding="utf-8"))
    posts = [{"nom": n, "compte": account, "categories": [n, *c], "depart": 0,
              "date": default_date, "virement": 0}
             for account, group in (("PR", PR_POSTS), ("Épargne", SAVING_POSTS))
             for n, c in group]
    return {"postes": posts, "mois": {}, "corrections": []}


def compute_balances(rows, period_key, config, hierarchy) -> dict:
    """Solde de chaque provision et enveloppe à la fin de la période choisie."""
    month = [r for r in rows if r.get("period") == period_key]
    start, end = month[0]["period_start"], month[0]["period_end"]
    rows = [r for r in rows if r["date"].date() < end]

    def matches(row, post):
        category, seen = row["category"], set()
        wanted = {c.casefold() for c in post["categories"]}
        while category and category not in seen:
            if category.casefold() in wanted:
                return True
            seen.add(category)
            category = hierarchy.get(category)
        return False

    posts = [dict(p) for p in config["postes"]]
    spaces = {r["space"] for r in rows if r["account"] == "N26" and r.get("space")
              and r["space"].casefold() != "compte courant"}
    known = {p["nom"] for p in posts if p["compte"] == "N26"}
    first = f"{start:%Y-%m-%d}"
    posts += [{"nom": n, "compte": "N26", "categories": [], "depart": 0, "date": first}
              for n in sorted(spaces - known)]

    funded = {}  # période -> date du premier virement reçu sur PR
    for r in sorted(rows, key=lambda r: r["date"]):
        if r["account"] == "PR" and r["internal"] and r["amount"] > 0 and r.get("period"):
            funded.setdefault(r["period"], (r["date"].date(), r["period_start"]))

    for post in posts:
        since = datetime.strptime(post["date"], "%Y-%m-%d").date()
        moves = []  # (date, montant signé, libellé)
        for r in rows:
            if post["compte"] == "N26":
                if r["account"] == "N26" and r.get("space") == post["nom"]:
                    moves.append((r["date"].date(), r["amount"], r["label"]))
            elif post["compte"] == "PR":
                if r["account"] == "PR" and not r["internal"] and matches(r, post):
                    moves.append((r["date"].date(), r["amount"], r["label"]))
            elif r["account"] == "CC" and r["amount"] < 0 and matches(r, post):
                moves.append((r["date"].date(), -r["amount"], r["label"]))
        if post["compte"] == "PR":
            for day, period_start in funded.values():
                reference = f"{period_start + timedelta(days=15):%Y-%m}"
                share = config["mois"].get(reference, {}).get(post["nom"], post["virement"])
                if share:
                    moves.append((day, share, "Part du virement CC → PR"))
        for fix in config["corrections"]:
            if fix["nom"] == post["nom"]:
                day = datetime.strptime(fix["date"], "%Y-%m-%d").date()
                if day < end:
                    moves.append((day, fix["montant"], "Correction manuelle"))
        moves = sorted(m for m in moves if m[0] >= since)
        current = [m for m in moves if m[0] >= start]
        post["debut"] = post["depart"] + sum(m[1] for m in moves if m[0] < start)
        post["entre"] = sum(m[1] for m in current if m[1] > 0)
        post["paye"] = -sum(m[1] for m in current if m[1] < 0)
        post["reste"] = post["debut"] + post["entre"] - post["paye"]
        post["detail"] = current

    provisions = [p for p in posts if p["compte"] == "PR"]
    outside = [r for r in month if r["amount"] < 0 and not r["internal"] and (
        (r["account"] == "CC" and any(matches(r, p) for p in provisions))
        or (r["account"] == "PR" and not any(matches(r, p) for p in provisions)))]
    balance = next((r["balance"] for r in sorted(rows, key=lambda r: r["date"], reverse=True)
                    if r["account"] == "PR" and r.get("balance") is not None), None)
    return {"posts": posts, "outside": outside, "balance": balance, "start": start}


def combine_dashboards(pages: list[tuple[str, str]], selected: str, ongoing: bool) -> str:
    """Une seule page : menu des mois à gauche, un tableau de bord par mois."""
    menu, views, year = "", "", ""
    for index, (key, page) in enumerate(pages):
        title = page.split("<title>Tableau de bord : ", 1)[1].split("</title>", 1)[0]
        month, this_year = title.rsplit(" ", 1)
        if this_year != year:
            year = this_year
            menu += f'<div class="year">{year}</div>'
        body = page.split("<body>", 1)[1].rsplit("</body>", 1)[0]
        # identifiants distincts d'un mois à l'autre
        body = body.replace('id="legende', f'id="m{index}-legende').replace(
            "getElementById('legende", f"getElementById('m{index}-legende")
        current = key == selected
        dot = " <span title='En cours'>●</span>" if index == 0 and ongoing else ""
        menu += (f'<button data-month="{index}" aria-current="{str(current).lower()}">'
                 f'{month.capitalize()}{dot}</button>')
        views += f'<div class="month" id="month{index}"{"" if current else " hidden"}>{body}</div>'
    head = pages[0][1].split("<body>", 1)[0].replace("</style>", """
body{max-width:880px;display:flex;gap:12px;align-items:flex-start}
nav{width:130px;flex:none;position:sticky;top:12px;max-height:90vh;overflow:auto;background:var(--card);border:1px solid var(--line);border-radius:12px;padding:8px}
nav .year{font-size:12px;color:var(--soft);margin:6px 8px 2px}
nav button{display:block;width:100%;border:0;background:none;color:var(--text);font:inherit;text-align:left;padding:6px 8px;border-radius:8px;cursor:pointer;white-space:nowrap}
nav button[aria-current=true]{background:var(--text);color:var(--card);font-weight:600}
main{flex:1;min-width:0}
@media (max-width:700px){body{display:block}nav{width:auto;display:flex;align-items:center;margin-bottom:12px;z-index:1}nav button{width:auto}}
</style>""")
    script = """<script>
document.querySelectorAll('nav button').forEach(function(button){button.onclick=function(){
document.querySelectorAll('nav button').forEach(function(b){b.setAttribute('aria-current',b===button)});
document.querySelectorAll('.month').forEach(function(m){m.hidden=m.id!=='month'+button.dataset.month});
window.scrollTo(0,0)}})
</script>"""
    return f'{head}<body><nav aria-label="Mois">{menu}</nav><main>{views}</main>{script}</body></html>'


def build_monthly_dashboard(rows, keys, selected, latest_is_current, hierarchy,
                            budgets, items, config) -> str:
    """keys : périodes, de la plus récente à la plus ancienne."""
    first_start = min((p["date"] for p in config["postes"]), default="")
    hidden = set(config.get("masques", []))
    pages = []
    for index, key in enumerate(keys):
        start = next(r["period_start"] for r in rows if r.get("period") == key)
        available = f"{start:%Y-%m-%d}" >= first_start
        balances = {"posts": [], "balance": None}
        if available:
            balances = compute_balances(rows, key, config, hierarchy)
            balances["posts"] = [p for p in balances["posts"]
                                 if not (p["compte"] == "N26" and p["nom"] in hidden)]
        page = build_dashboard(rows, key, hierarchy, budgets, items,
                               index == 0 and latest_is_current, balances)
        if not available:
            page = page.replace(
                "<h2>Provisions, Enveloppes et Epargnes</h2>",
                "<h2>Provisions, Enveloppes et Epargnes</h2>"
                "<p>Non disponible : ce mois précède tes montants de départ.</p>")
        pages.append((key, page))
    return combine_dashboards(pages, selected, latest_is_current)


class BudgetApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("Budget local — CSV vers HTML")
        self.geometry("1225x792")
        self.minsize(780, 600)
        self.rows: list[dict] = []
        self.internal_rows: list[dict] = []
        self.source_rows: list[dict[str, str]] = []
        self.headers: list[str] = []
        self.current_month = ""
        self.period_labels: dict[str, str] = {}
        self.category_choices: list[str] = []
        self.category_analysis_visible = False
        self.category_management_visible = False
        self.rule_management_visible = False
        self.period_trigger_visible = False
        self.category_budget_management_visible = False
        self.period_trigger_operation_vars: dict[str, tk.BooleanVar] = {}
        self.import_directory = DEFAULT_IMPORT_DIRECTORY
        load_error = ""
        try:
            self.learning = load_learning()
        except (OSError, ValueError) as exc:
            self.learning = {"labels": {}, "merchants": {}}
            load_error = str(exc)
        self.period_trigger_settings = normalize_period_trigger_settings(
            self.learning.get("period_trigger_settings")
        )
        self.categories_budgets = self.learning.get("categories_budgets", {})
        self._build_ui()
        self.load_directory(DEFAULT_IMPORT_DIRECTORY)
        if load_error:
            messagebox.showerror("Apprentissage indisponible", load_error)

    def _build_ui(self) -> None:
        style = ttk.Style(self)
        style.configure("Title.TLabel", font=("TkDefaultFont", 22, "bold"))
        style.configure("Heading.TLabel", font=("TkDefaultFont", 12, "bold"))

        main_frame = ttk.Frame(self)
        main_frame.pack(fill="both", expand=True)

        canvas = tk.Canvas(main_frame)
        scrollbar_v = ttk.Scrollbar(main_frame, orient="vertical", command=canvas.yview)
        scrollbar_h = ttk.Scrollbar(main_frame, orient="horizontal", command=canvas.xview)
        scrollable_frame = ttk.Frame(canvas)

        scrollable_frame.bind(
            "<Configure>",
            lambda e: canvas.configure(scrollregion=canvas.bbox("all"))
        )

        canvas.create_window((0, 0), window=scrollable_frame, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar_v.set, xscrollcommand=scrollbar_h.set)

        canvas.pack(side="left", fill="both", expand=True)
        scrollbar_v.pack(side="right", fill="y")
        scrollbar_h.pack(side="bottom", fill="x")

        main = ttk.Frame(scrollable_frame, padding=12)
        main.pack(fill="both", expand=True)
        title_row = ttk.Frame(main)
        title_row.pack(fill="x")
        ttk.Label(title_row, text="Budget mensuel local", style="Title.TLabel").pack(
            side="left"
        )
        top_buttons = ttk.Frame(title_row)
        top_buttons.pack(side="right")
        ttk.Button(
            top_buttons,
            text="Mettre à jour",
            command=self.update_app,
        ).pack(fill="x")
        ttk.Button(
            top_buttons,
            text="Fermer",
            command=self.destroy,
        ).pack(fill="x", pady=(6, 0))
        controls = ttk.LabelFrame(main, text="1. Répertoire CSV", padding=8)
        controls.pack(fill="x")
        button_row = ttk.Frame(controls)
        button_row.pack(fill="x")
        ttk.Button(
            button_row,
            text="Choisir un dossier…",
            command=self.choose_directory,
        ).pack(side="left")
        ttk.Button(button_row, text="Analyser", command=self.analyze).pack(side="left", padx=(10, 0))
        self.mapping_toggle_button = ttk.Button(
            button_row,
            text="Afficher les colonnes",
            command=self.toggle_mapping,
        )
        self.mapping_toggle_button.pack(side="left", padx=(10, 0))
        self.directory_label = ttk.Label(button_row, text=str(DEFAULT_IMPORT_DIRECTORY), wraplength=500)
        self.directory_label.pack(side="left", padx=12)

        self.mapping_frame = ttk.LabelFrame(main, text="2. Colonnes", padding=8)
        self.mapping_visible = False
        self.mapping_vars = {}
        fields = (
            ("date", "Date"),
            ("amount", "Montant"),
            ("label", "Libellé"),
            ("category", "Catégorie (facultatif)"),
        )
        for index, (key, label) in enumerate(fields):
            ttk.Label(self.mapping_frame, text=label).grid(row=index, column=0, sticky="w", pady=4)
            variable = tk.StringVar()
            combo = ttk.Combobox(self.mapping_frame, textvariable=variable, state="readonly", width=34)
            combo.grid(row=index, column=1, sticky="w", padx=10)
            self.mapping_vars[key] = (variable, combo)

        self.options_frame = ttk.LabelFrame(main, text="3. Période budget", padding=8)
        self.options_frame.pack(fill="x")
        ttk.Label(self.options_frame, text="Période budget").grid(
            row=0, column=0, sticky="w"
        )
        self.month_var = tk.StringVar()
        self.month_combo = ttk.Combobox(
            self.options_frame, textvariable=self.month_var, state="readonly", width=34
        )
        self.month_combo.bind(
            "<<ComboboxSelected>>",
            lambda _event: (self.refresh(), self.refresh_unknown_operations()),
        )
        self.month_combo.grid(row=0, column=1, sticky="w", padx=10)
        ttk.Button(self.options_frame, text="Actualiser", command=self.refresh).grid(
            row=0, column=2, padx=(20, 0)
        )
        ttk.Button(
            self.options_frame,
            text="Visualisation HTML",
            command=self.visualize_html,
        ).grid(row=0, column=3, padx=(10, 0))
        ttk.Button(
            self.options_frame,
            text="Tableau de bord",
            command=self.visualize_dashboard,
        ).grid(row=0, column=4, padx=(10, 0))

        self.status = tk.StringVar(value="Chargement du dossier CSV par défaut…")
        ttk.Label(main, textvariable=self.status).pack(anchor="w", pady=(14, 8))

        learning_frame = ttk.LabelFrame(main, text="4. Apprentissage des catégories", padding=8)
        learning_frame.pack(fill="x", pady=(0, 14))
        # Ligne de saisie et boutons dans deux cadres distincts : les colonnes
        # de l'un n'élargissent pas celles de l'autre.
        input_row = ttk.Frame(learning_frame)
        input_row.pack(anchor="w")
        toggle_row = ttk.Frame(learning_frame)
        toggle_row.pack(anchor="w", pady=(8, 0))
        ttk.Label(input_row, text="Opération inconnue").grid(row=0, column=0, sticky="w")
        self.unknown_var = tk.StringVar()
        self.unknown_combo = ttk.Combobox(
            input_row, textvariable=self.unknown_var, state="readonly", width=30
        )
        self.unknown_combo.grid(row=0, column=1, sticky="w", padx=(4, 0))
        ttk.Label(input_row, text="Catégorie").grid(row=0, column=2, sticky="w", padx=(8, 0))
        self.learn_category_var = tk.StringVar()
        self.learn_category_combo = ttk.Combobox(
            input_row,
            textvariable=self.learn_category_var,
            state="normal",
            width=18,
        )
        self.learn_category_combo.bind(
            "<KeyRelease>",
            self.on_category_typed,
        )
        self.learn_category_combo.bind(
            "<<ComboboxSelected>>",
            lambda _event: self.refresh_category_choices(),
        )
        self.learn_category_combo.grid(row=0, column=3, sticky="w", padx=(4, 0))
        ttk.Button(input_row, text="Apprendre", command=self.learn_category).grid(
            row=0, column=4, sticky="w", padx=(8, 0)
        )
        ttk.Button(
            input_row,
            text="Catégoriser uniquement",
            command=self.categorize_one_operation,
        ).grid(row=0, column=5, sticky="w", padx=(4, 0))
        self.unknown_period_only_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            input_row,
            text="Période sélectionnée uniquement",
            variable=self.unknown_period_only_var,
            command=self.refresh_unknown_operations,
        ).grid(row=1, column=0, columnspan=3, sticky="w", pady=(4, 0))
        self.category_management_button = ttk.Button(
            toggle_row,
            text="▶ Gérer les catégories",
            command=self.toggle_category_management,
        )
        self.category_management_button.grid(row=0, column=0, sticky="ew", padx=(0, 4), pady=2)
        self.rule_management_button = ttk.Button(
            toggle_row,
            text="▶ Règles de catégorisations",
            command=self.toggle_rule_management,
        )
        self.rule_management_button.grid(row=0, column=1, sticky="ew", padx=(0, 4), pady=2)
        self.category_analysis_button = ttk.Button(
            toggle_row,
            text="▶ Analyser les catégorisations",
            command=self.toggle_category_analysis,
        )
        self.category_analysis_button.grid(row=0, column=2, sticky="ew", padx=(0, 4), pady=2)
        self.period_trigger_button = ttk.Button(
            toggle_row,
            text="▶ Critères des périodes",
            command=self.toggle_period_trigger,
        )
        self.period_trigger_button.grid(row=1, column=0, sticky="ew", padx=(0, 4), pady=2)
        self.category_budget_management_button = ttk.Button(
            toggle_row,
            text="▶ Gérer les budgets par catégories",
            command=self.toggle_category_budget_management,
        )
        self.category_budget_management_button.grid(row=1, column=1, sticky="ew", padx=(0, 4), pady=2)
        self.internal_button = ttk.Button(
            toggle_row,
            text="▶ Mouvements internes",
            command=self.toggle_internal_section,
        )
        self.internal_button.grid(row=1, column=2, sticky="ew", padx=(0, 4), pady=2)
        self.balance_button = ttk.Button(toggle_row, text="▶ Provisions, Enveloppes et Epargnes", command=self.toggle_balances)
        self.balance_button.grid(row=2, column=0, sticky="ew", padx=(0, 4), pady=2)

        self.category_management_frame = ttk.LabelFrame(
            main,
            text="5. Gestion des catégories",
            padding=8,
        )
        ttk.Label(
            self.category_management_frame,
            text="Catégorie",
        ).grid(row=0, column=0, sticky="w")
        self.managed_category_var = tk.StringVar()
        self.managed_category_combo = ttk.Combobox(
            self.category_management_frame,
            textvariable=self.managed_category_var,
            state="normal",
            width=20,
        )
        self.managed_category_combo.grid(row=0, column=1, sticky="w", padx=4)
        self.managed_category_combo.bind(
            "<<ComboboxSelected>>",
            lambda _event: self.on_managed_category_selected(),
        )
        ttk.Label(
            self.category_management_frame,
            text="Sous-catégorie de",
        ).grid(row=0, column=2, sticky="w", padx=(4, 0))
        self.managed_parent_var = tk.StringVar(value="Aucune")
        self.managed_parent_combo = ttk.Combobox(
            self.category_management_frame,
            textvariable=self.managed_parent_var,
            state="normal",
            width=20,
        )
        self.managed_parent_combo.grid(row=0, column=3, sticky="w", padx=4)
        ttk.Label(
            self.category_management_frame,
            text="Nouveau nom",
        ).grid(row=0, column=4, sticky="w", padx=(4, 0))
        self.managed_new_name_var = tk.StringVar()
        ttk.Entry(
            self.category_management_frame,
            textvariable=self.managed_new_name_var,
            width=20,
        ).grid(row=0, column=5, sticky="w", padx=4)

        ttk.Button(
            self.category_management_frame,
            text="Renommer",
            command=self.rename_managed_category,
        ).grid(row=1, column=0, sticky="w", pady=(12, 0))
        ttk.Button(
            self.category_management_frame,
            text="Créer / ranger",
            command=self.manage_category,
        ).grid(row=1, column=1, sticky="w", padx=4, pady=(12, 0))
        ttk.Button(
            self.category_management_frame,
            text="Retirer du parent",
            command=self.remove_category_parent,
        ).grid(row=1, column=2, sticky="w", padx=4, pady=(12, 0))
        ttk.Button(
            self.category_management_frame,
            text="Supprimer",
            command=self.delete_category,
        ).grid(row=1, column=3, sticky="w", padx=4, pady=(12, 0))

        self.category_management_text = tk.Text(
            self.category_management_frame,
            height=7,
            wrap="word",
            state="disabled",
            font=("TkDefaultFont", 11),
        )
        self.category_management_text.grid(
            row=2,
            column=0,
            columnspan=6,
            sticky="nsew",
            pady=(12, 0),
        )

        self.rule_management_frame = ttk.LabelFrame(
            main,
            text="5. Règles de catégorisations",
            padding=8,
        )
        ttk.Label(
            self.rule_management_frame,
            text="Règle permanente",
        ).grid(row=0, column=0, sticky="w")
        self.rule_var = tk.StringVar()
        self.rule_combo = ttk.Combobox(
            self.rule_management_frame,
            textvariable=self.rule_var,
            state="readonly",
            width=48,
        )
        self.rule_combo.grid(row=0, column=1, sticky="w", padx=10)
        ttk.Button(
            self.rule_management_frame,
            text="Supprimer la règle",
            command=self.delete_permanent_rule,
        ).grid(row=0, column=2, sticky="w", padx=(10, 0))

        self.rule_text = tk.Text(
            self.rule_management_frame,
            height=8,
            wrap="word",
            state="disabled",
            font=("TkDefaultFont", 11),
        )
        self.rule_text.grid(
            row=1,
            column=0,
            columnspan=3,
            sticky="nsew",
            pady=(12, 0),
        )

        self.period_trigger_frame = ttk.LabelFrame(
            main,
            text="5. Critères des périodes",
            padding=8,
        )
        ttk.Label(
            self.period_trigger_frame,
            text="Jour début",
        ).grid(row=0, column=0, sticky="w")
        self.period_day_start_var = tk.StringVar(
            value=str(self.period_trigger_settings["day_start"])
        )
        ttk.Spinbox(
            self.period_trigger_frame,
            from_=1,
            to=31,
            textvariable=self.period_day_start_var,
            width=7,
        ).grid(row=0, column=1, sticky="w", padx=10)
        ttk.Label(
            self.period_trigger_frame,
            text="Jour fin",
        ).grid(row=0, column=2, sticky="w", padx=(12, 0))
        self.period_day_end_var = tk.StringVar(
            value=str(self.period_trigger_settings["day_end"])
        )
        ttk.Spinbox(
            self.period_trigger_frame,
            from_=1,
            to=31,
            textvariable=self.period_day_end_var,
            width=7,
        ).grid(row=0, column=3, sticky="w", padx=10)
        ttk.Label(
            self.period_trigger_frame,
            text="Montant minimum (€)",
        ).grid(row=0, column=4, sticky="w", padx=(12, 0))
        self.period_minimum_var = tk.StringVar(
            value=str(self.period_trigger_settings["minimum_amount"]).replace(".0", "")
        )
        ttk.Entry(
            self.period_trigger_frame,
            textvariable=self.period_minimum_var,
            width=12,
        ).grid(row=0, column=5, sticky="w", padx=10)
        ttk.Button(
            self.period_trigger_frame,
            text="Appliquer les critères",
            command=self.apply_period_trigger_settings,
        ).grid(row=0, column=6, sticky="w", padx=(12, 0))

        ttk.Label(
            self.period_trigger_frame,
            text="Opérations déclencheuses",
        ).grid(row=1, column=0, columnspan=7, sticky="w", pady=(14, 6))
        self.period_trigger_list_frame = ttk.Frame(self.period_trigger_frame)
        self.period_trigger_list_frame.grid(
            row=2,
            column=0,
            columnspan=7,
            sticky="ew",
        )

        self.budget_management_frame = ttk.LabelFrame(
            main,
            text="5. Gestion des budgets par catégories",
            padding=8,
        )
        self.budget_category_var = tk.StringVar()
        self.budget_amount_var = tk.StringVar()
        self.budget_display_mode = tk.IntVar(value=0)
        ttk.Label(self.budget_management_frame, text="Catégorie").grid(row=0, column=0, sticky="w")
        self.budget_category_combo = ttk.Combobox(
            self.budget_management_frame,
            textvariable=self.budget_category_var,
            state="normal",
            width=28,
        )
        self.budget_category_combo.grid(row=0, column=1, sticky="w", padx=10)
        self.budget_category_combo.bind(
            "<<ComboboxSelected>>",
            self.on_budget_category_selected,
        )
        ttk.Label(self.budget_management_frame, text="Budget (€)").grid(row=0, column=2, sticky="w", padx=(12, 0))
        ttk.Entry(
            self.budget_management_frame,
            textvariable=self.budget_amount_var,
            width=15,
        ).grid(row=0, column=3, sticky="w", padx=10)
        ttk.Button(
            self.budget_management_frame,
            text="Enregistrer",
            command=self.save_category_budget,
        ).grid(row=0, column=4, sticky="w", padx=10)
        self.budget_info_label = ttk.Label(self.budget_management_frame, text="", wraplength=500)
        self.budget_info_label.grid(row=1, column=0, columnspan=5, sticky="w", pady=(8, 0))
        ttk.Frame(self.budget_management_frame, height=8).grid(row=2, column=0, columnspan=5)
        ttk.Label(self.budget_management_frame, text="Affichage:").grid(row=3, column=0, sticky="w")
        ttk.Radiobutton(
            self.budget_management_frame,
            text="Masqué",
            variable=self.budget_display_mode,
            value=0,
            command=self.refresh_category_budget_management,
        ).grid(row=2, column=1, sticky="w", padx=10)
        ttk.Radiobutton(
            self.budget_management_frame,
            text="Valorisées uniquement",
            variable=self.budget_display_mode,
            value=1,
            command=self.refresh_category_budget_management,
        ).grid(row=2, column=2, sticky="w", padx=10)
        ttk.Radiobutton(
            self.budget_management_frame,
            text="Tout afficher",
            variable=self.budget_display_mode,
            value=2,
            command=self.refresh_category_budget_management,
        ).grid(row=2, column=3, sticky="w", padx=10)
        self.budget_list_frame = ttk.Frame(self.budget_management_frame)
        self.budget_list_frame.grid(
            row=3,
            column=0,
            columnspan=5,
            sticky="ew",
            pady=(14, 0),
        )

        self.category_analysis_frame = ttk.LabelFrame(
            main,
            text="6. Analyse des catégorisations",
            padding=8,
        )
        ttk.Label(
            self.category_analysis_frame,
            text="Catégorie",
        ).grid(row=0, column=0, sticky="w")
        self.category_analysis_var = tk.StringVar()
        self.category_analysis_combo = ttk.Combobox(
            self.category_analysis_frame,
            textvariable=self.category_analysis_var,
            state="readonly",
            width=28,
        )
        self.category_analysis_combo.grid(row=0, column=1, sticky="w", padx=10)
        self.category_analysis_combo.bind(
            "<<ComboboxSelected>>",
            lambda _event: self.refresh_category_analysis(),
        )
        self.show_rank_one_var = tk.BooleanVar(value=True)
        self.show_subcategories_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            self.category_analysis_frame,
            text="Rang 1",
            variable=self.show_rank_one_var,
            command=self.refresh_category_analysis,
        ).grid(row=0, column=2, sticky="w", padx=(14, 0))
        ttk.Checkbutton(
            self.category_analysis_frame,
            text="Sous catégories",
            variable=self.show_subcategories_var,
            command=self.refresh_category_analysis,
        ).grid(row=0, column=3, sticky="w", padx=(10, 0))
        ttk.Label(
            self.category_analysis_frame,
            text="Rattachement",
        ).grid(row=1, column=0, sticky="w", pady=(12, 0))
        self.category_relationship_var = tk.StringVar()
        ttk.Label(
            self.category_analysis_frame,
            textvariable=self.category_relationship_var,
        ).grid(row=1, column=1, columnspan=3, sticky="w", padx=10, pady=(12, 0))
        self.category_total_var = tk.StringVar()
        ttk.Label(
            self.category_analysis_frame,
            text="Total",
        ).grid(row=2, column=0, sticky="w", pady=(12, 0))
        ttk.Label(
            self.category_analysis_frame,
            textvariable=self.category_total_var,
        ).grid(row=2, column=1, columnspan=5, sticky="w", padx=10, pady=(12, 0))
        ttk.Label(
            self.category_analysis_frame,
            text="Opération",
        ).grid(row=3, column=0, sticky="w", pady=(12, 0))
        self.category_operation_var = tk.StringVar()
        self.category_operation_combo = ttk.Combobox(
            self.category_analysis_frame,
            textvariable=self.category_operation_var,
            state="readonly",
            width=48,
        )
        self.category_operation_combo.grid(
            row=3,
            column=1,
            sticky="w",
            padx=10,
            pady=(12, 0),
        )
        ttk.Button(
            self.category_analysis_frame,
            text="Exclure l'opération",
            command=self.exclude_operation,
        ).grid(row=3, column=2, sticky="w", padx=(10, 0), pady=(12, 0))
        ttk.Button(
            self.category_analysis_frame,
            text=INTERNAL_CATEGORY,
            command=self.mark_analysis_internal,
        ).grid(row=3, column=3, sticky="w", padx=(10, 0), pady=(12, 0))

        self.category_analysis_text = tk.Text(
            self.category_analysis_frame,
            height=8,
            wrap="word",
            state="disabled",
            font=("TkDefaultFont", 11),
        )
        self.category_analysis_text.grid(
            row=4,
            column=0,
            columnspan=3,
            sticky="nsew",
            pady=(12, 0),
        )

        self.internal_frame = ttk.LabelFrame(
            main, text="Mouvements internes de la période", padding=8)
        columns = ("Date", "Montant", "Compte", "Libellé", "Raison")
        self.internal_tree = ttk.Treeview(
            self.internal_frame, columns=columns, show="headings", height=7)
        for column, width in zip(columns, (90, 90, 110, 260, 160)):
            self.internal_tree.heading(column, text=column)
            self.internal_tree.column(column, width=width)
        self.internal_tree.pack(fill="x")
        ttk.Button(self.internal_frame, text="Rétablir",
                   command=self.restore_internal).pack(anchor="e", pady=(8, 0))
        self.internal_options = {}

        self.balance_frame = ttk.LabelFrame(main, text="Provisions, Enveloppes et Epargnes", padding=8)
        self.balance_info = tk.StringVar()
        ttk.Label(self.balance_frame, textvariable=self.balance_info).pack(anchor="w")
        self.balance_tree = ttk.Treeview(
            self.balance_frame, columns=("debut", "entre", "paye", "reste"), height=12)
        self.balance_tree.heading("#0", text="Poste")
        self.balance_tree.column("#0", width=380)
        for column, title in zip(("debut", "entre", "paye", "reste"),
                                 ("Début", "Entré", "Payé", "Reste")):
            self.balance_tree.heading(column, text=title)
            self.balance_tree.column(column, width=100, anchor="e")
        self.balance_tree.pack(fill="x")
        self.balance_tree.bind("<<TreeviewSelect>>", self.on_balance_selected)
        editor = ttk.Frame(self.balance_frame)
        editor.pack(fill="x", pady=(8, 0))
        self.balance_vars = {}
        for index, (key, title) in enumerate((
                ("depart", "Montant de départ"), ("date", "Date (AAAA-MM-JJ)"),
                ("virement", "Part mensuelle (PR)"), ("mois", "Part ce mois seulement"),
                ("correction", "Correction (+/-)"))):
            ttk.Label(editor, text=title).grid(row=0, column=index, sticky="w")
            self.balance_vars[key] = tk.StringVar()
            ttk.Entry(editor, textvariable=self.balance_vars[key], width=16).grid(
                row=1, column=index, sticky="w", padx=(0, 6))
        ttk.Button(editor, text="Enregistrer", command=self.save_balance).grid(row=1, column=5)
        ttk.Button(editor, text="Masquer / Rétablir l’enveloppe",
                   command=self.toggle_envelope).grid(row=2, column=0, columnspan=3,
                                                      sticky="w", pady=(8, 0))
        self.balance_posts = {}

        self.output_frame = ttk.LabelFrame(main, text="Résumé", padding=8)
        self.output_frame.pack(fill="both", expand=True)
        self.summary = tk.Text(self.output_frame, height=14, wrap="word", state="disabled", font=("TkDefaultFont", 11))
        self.summary.pack(fill="both", expand=True)

    def update_app(self) -> None:
        try:
            status, details = pull_latest(PROJECT_ROOT)
        except (OSError, subprocess.TimeoutExpired) as exc:
            messagebox.showerror("Mise à jour impossible", str(exc))
            return

        if status == "error":
            messagebox.showerror("Mise à jour impossible", details)
            return
        if status == "current":
            messagebox.showinfo("Mise à jour", details)
            return

        messagebox.showinfo("Mise à jour", details)
        os.execv(sys.executable, [sys.executable, str(Path(__file__).resolve())])

    def toggle_mapping(self) -> None:
        if self.mapping_visible:
            self.mapping_frame.pack_forget()
            self.mapping_toggle_button.configure(text="Afficher les colonnes")
            self.mapping_visible = False
        else:
            self.mapping_frame.pack(before=self.options_frame, fill="x", pady=14)
            self.mapping_toggle_button.configure(text="Masquer les colonnes")
            self.mapping_visible = True

    def toggle_category_analysis(self) -> None:
        if self.category_analysis_visible:
            self.category_analysis_frame.pack_forget()
            self.category_analysis_visible = False
            self.category_analysis_button.configure(text="▶ Analyser les catégorisations")
        else:
            self.category_analysis_frame.pack(
                before=self.output_frame,
                fill="x",
                pady=(0, 14),
            )
            self.category_analysis_visible = True
            self.category_analysis_button.configure(text="▼ Analyser les catégorisations")
            self.refresh_category_analysis()

    def toggle_period_trigger(self) -> None:
        if self.period_trigger_visible:
            self.period_trigger_frame.pack_forget()
            self.period_trigger_visible = False
            self.period_trigger_button.configure(text="▶ Critères des périodes")
        else:
            before = self.output_frame
            if self.category_analysis_visible:
                before = self.category_analysis_frame
            if self.category_management_visible:
                before = self.category_management_frame
            if self.rule_management_visible:
                before = self.rule_management_frame
            self.period_trigger_frame.pack(
                before=before,
                fill="x",
                pady=(0, 14),
            )
            self.period_trigger_visible = True
            self.period_trigger_button.configure(text="▼ Critères des périodes")
            self.refresh_period_trigger_menu()

    def toggle_category_budget_management(self) -> None:
        if self.category_budget_management_visible:
            self.budget_management_frame.pack_forget()
            self.category_budget_management_visible = False
            self.category_budget_management_button.configure(text="▶ Gérer les budgets par catégories")
        else:
            before = self.output_frame
            if self.category_analysis_visible:
                before = self.category_analysis_frame
            if self.category_management_visible:
                before = self.category_management_frame
            if self.rule_management_visible:
                before = self.rule_management_frame
            if self.period_trigger_visible:
                before = self.period_trigger_frame
            self.budget_management_frame.pack(
                before=before,
                fill="x",
                pady=(0, 14),
            )
            self.category_budget_management_visible = True
            self.category_budget_management_button.configure(text="▼ Gérer les budgets par catégories")
            self.refresh_category_budget_management()

    def refresh_category_budget_management(self) -> None:
        all_categories = get_all_categories(self.learning)
        self.budget_category_combo["values"] = sorted(all_categories, key=str.casefold)
        self.budget_category_var.set("")
        self.budget_amount_var.set("")
        display_mode = self.budget_display_mode.get()
        if display_mode == 0:
            self.budget_list_frame.grid_remove()
            return
        self.budget_list_frame.grid(
            row=3,
            column=0,
            columnspan=5,
            sticky="ew",
            pady=(14, 0),
        )
        for child in self.budget_list_frame.winfo_children():
            child.destroy()
        if not all_categories:
            ttk.Label(self.budget_list_frame, text="Aucune catégorie disponible.").pack(anchor="w")
            return
        hierarchy = self.learning.get("category_hierarchy", {})
        budgets = self.categories_budgets or {}
        sorted_categories = sorted(all_categories, key=str.casefold)
        for category in sorted_categories:
            if display_mode == 1:
                budget = budgets.get(category, 0)
                children = [child for child, parent in hierarchy.items() if parent == category]
                has_children_budget = any(budgets.get(child, 0) > 0 for child in children)
                if budget <= 0 and not has_children_budget:
                    continue
            budget = budgets.get(category, 0)
            children = [child for child, parent in hierarchy.items() if parent == category]
            children_budget_sum = sum(budgets.get(child, 0) for child in children)
            total_budget = budget + children_budget_sum
            child_labels = []
            for child in children:
                child_b = budgets.get(child, 0)
                if child_b > 0:
                    child_labels.append(f"{child}: {euro(child_b)}")
            child_str = ", ".join(child_labels) if child_labels else ""
            budget_status = f"Budget: {euro(budget)}"
            if children:
                budget_status += f" (Total avec sous-catégories: {euro(total_budget)})"
                if child_str:
                    budget_status += f" [{child_str}]"
            ttk.Label(
                self.budget_list_frame,
                text=f"{category}: {budget_status}",
            ).pack(anchor="w", pady=2)

    def save_category_budget(self) -> None:
        category = self.budget_category_var.get().strip()
        amount_str = self.budget_amount_var.get().strip()
        if not category:
            messagebox.showerror("Erreur", "Veuillez sélectionner une catégorie.")
            return
        if not amount_str:
            messagebox.showerror("Erreur", "Veuillez entrer un montant.")
            return
        try:
            amount = float(amount_str.replace(",", "."))
        except ValueError:
            messagebox.showerror("Erreur", "Montant invalide.")
            return
        updated_budgets = dict(self.categories_budgets)
        updated_budgets[category] = amount
        updated = dict(self.learning)
        updated["categories_budgets"] = updated_budgets
        try:
            save_learning(updated)
        except OSError as exc:
            messagebox.showerror("Sauvegarde impossible", f"Impossible d'enregistrer le budget : {exc}")
            return
        self.learning = updated
        self.categories_budgets = updated_budgets
        self.refresh_category_budget_management()

    def on_budget_category_selected(self, event=None) -> None:
        category = self.budget_category_var.get().strip()
        if not category:
            self.budget_amount_var.set("")
            self.budget_info_label.configure(text="")
            return
        budgets = self.categories_budgets or {}
        budget = budgets.get(category, 0)
        hierarchy = self.learning.get("category_hierarchy", {})
        children = [child for child, parent in hierarchy.items() if parent == category]
        children_budget_sum = sum(budgets.get(child, 0) for child in children)
        total_budget = budget + children_budget_sum
        child_labels = []
        for child in children:
            child_b = budgets.get(child, 0)
            if child_b > 0:
                child_labels.append(f"{child}: {euro(child_b)}")
        child_str = ", ".join(child_labels) if child_labels else ""
        budget_status = f"Budget: {euro(budget)}"
        if children:
            budget_status += f" (Total avec sous-catégories: {euro(total_budget)})"
            if child_str:
                budget_status += f" [{child_str}]"
        self.budget_amount_var.set(str(budget) if budget > 0 else "")
        self.budget_info_label.configure(text=f"{category}: {budget_status}")

    def apply_period_trigger_settings(self) -> None:
        try:
            settings = normalize_period_trigger_settings({
                "day_start": int(self.period_day_start_var.get()),
                "day_end": int(self.period_day_end_var.get()),
                "minimum_amount": float(
                    self.period_minimum_var.get().replace(",", ".")
                ),
                "excluded_operations": self.period_trigger_settings[
                    "excluded_operations"
                ],
            })
        except (TypeError, ValueError) as exc:
            messagebox.showerror("Critères invalides", str(exc))
            return

        self.period_trigger_settings = settings
        updated = dict(self.learning)
        updated["period_trigger_settings"] = settings
        try:
            save_learning(updated)
        except OSError as exc:
            messagebox.showerror(
                "Sauvegarde impossible",
                f"Impossible d'enregistrer les critères : {exc}",
            )
            return
        self.learning = updated
        self.analyze()

    def toggle_period_trigger_operation(
        self,
        operation_key: str,
        variable: tk.BooleanVar,
    ) -> None:
        excluded = set(self.period_trigger_settings["excluded_operations"])
        if variable.get():
            excluded.discard(operation_key)
        else:
            excluded.add(operation_key)
        settings = dict(self.period_trigger_settings)
        settings["excluded_operations"] = sorted(excluded)
        updated = dict(self.learning)
        updated["period_trigger_settings"] = settings
        try:
            save_learning(updated)
        except OSError as exc:
            messagebox.showerror(
                "Sauvegarde impossible",
                f"Impossible d'enregistrer l'opération : {exc}",
            )
            variable.set(not variable.get())
            return
        self.learning = updated
        self.period_trigger_settings = settings
        self.analyze()

    def refresh_period_trigger_menu(self) -> None:
        settings = normalize_period_trigger_settings(
            self.period_trigger_settings
        )
        self.period_trigger_settings = settings
        self.period_day_start_var.set(str(settings["day_start"]))
        self.period_day_end_var.set(str(settings["day_end"]))
        self.period_minimum_var.set(
            str(settings["minimum_amount"]).replace(".0", "")
        )

        for child in self.period_trigger_list_frame.winfo_children():
            child.destroy()
        self.period_trigger_operation_vars = {}
        matches = period_trigger_matches(self.rows, settings)
        excluded = set(settings["excluded_operations"])
        if not matches:
            ttk.Label(
                self.period_trigger_list_frame,
                text="Aucune opération ne correspond aux critères.",
            ).pack(anchor="w")
            return

        for index, row in enumerate(sorted(matches, key=lambda item: item["date"], reverse=True)):
            operation_key = operation_exclusion_key(
                row["date"],
                row["amount"],
                row["label"],
            )
            variable = tk.BooleanVar(value=operation_key not in excluded)
            self.period_trigger_operation_vars[operation_key] = variable
            ttk.Checkbutton(
                self.period_trigger_list_frame,
                text=(
                    f'{row["date"].strftime("%d/%m/%Y")}  '
                    f'{euro(row["amount"])}  '
                    f'{tag(row)}{row["label"]}'
                ),
                variable=variable,
                command=lambda key=operation_key, var=variable:
                    self.toggle_period_trigger_operation(key, var),
            ).grid(row=index, column=0, sticky="w", pady=2)

    def toggle_rule_management(self) -> None:
        if self.rule_management_visible:
            self.rule_management_frame.pack_forget()
            self.rule_management_visible = False
            self.rule_management_button.configure(text="▶ Règles de catégorisations")
        else:
            before = self.output_frame
            if self.category_analysis_visible:
                before = self.category_analysis_frame
            if self.category_management_visible:
                before = self.category_management_frame
            self.rule_management_frame.pack(
                before=before,
                fill="x",
                pady=(0, 14),
            )
            self.rule_management_visible = True
            self.rule_management_button.configure(text="▼ Règles de catégorisations")
            self.refresh_rule_management()

    def toggle_category_management(self) -> None:
        if self.category_management_visible:
            self.category_management_frame.pack_forget()
            self.category_management_visible = False
            self.category_management_button.configure(text="▶ Gérer les catégories")
        else:
            before = (
                self.category_analysis_frame
                if self.category_analysis_visible
                else self.output_frame
            )
            self.category_management_frame.pack(
                before=before,
                fill="x",
                pady=(0, 14),
            )
            self.category_management_visible = True
            self.category_management_button.configure(text="▼ Gérer les catégories")
            self.refresh_category_management()

    def choose_directory(self) -> None:
        directory = filedialog.askdirectory(
            initialdir=DEFAULT_IMPORT_DIRECTORY,
            mustexist=True,
        )
        if not directory:
            return
        self.load_directory(Path(directory))

    def load_directory(self, directory: Path) -> None:
        self.import_directory = directory.resolve()
        self.headers = []
        self.source_rows = []
        try:
            self.headers, self.source_rows, errors, duplicate_count = read_csv_directory(directory)
        except (OSError, ValueError) as exc:
            self.directory_label.configure(text=str(directory))
            self.status.set(str(exc))
            messagebox.showerror("Lecture impossible", str(exc))
            return

        choices = [""] + self.headers
        for key, (_, combo) in self.mapping_vars.items():
            combo["values"] = choices
        self.mapping_vars["date"][0].set(detect_column(self.headers, ("date opération", "date op", "date", "value")))
        self.mapping_vars["amount"][0].set(detect_column(self.headers, ("montant", "amount", "somme", "solde", "valeur")))
        self.mapping_vars["label"][0].set(detect_column(self.headers, (
            "libellé suggéré", "libelle suggere", "label", "description", "tiers", "libellé", "libelle"
        )))
        self.mapping_vars["category"][0].set(detect_column(self.headers, ("catég", "categ", "category")))
        self.directory_label.configure(text=str(directory))
        csv_count = sum(
            1
            for path in directory.iterdir()
            if path.is_file() and path.suffix.casefold() == ".csv"
        )
        self.status.set(
            f"{len(self.source_rows)} opérations trouvées dans "
            f"{csv_count} CSV"
            f" · {duplicate_count} doublon(s) ignoré(s)."
        )
        if errors:
            details = "\n".join(errors)
            messagebox.showwarning(
                "Certains CSV ont été ignorés",
                details,
            )
        self.analyze()

    def analyze(self) -> None:
        if not self.source_rows:
            messagebox.showwarning("Dossier CSV manquant", "Choisissez d’abord un dossier CSV.")
            return
        date_key = self.mapping_vars["date"][0].get()
        amount_key = self.mapping_vars["amount"][0].get()
        label_key = self.mapping_vars["label"][0].get()
        category_key = self.mapping_vars["category"][0].get()
        if not date_key or not amount_key:
            messagebox.showwarning("Colonnes manquantes", "Sélectionnez au moins les colonnes Date et Montant.")
            return

        parsed = []
        for index, source in enumerate(self.source_rows, start=1):
            date = parse_date(source.get("__date") or source.get(date_key, ""))
            amount = parse_amount(source.get("__amount") or source.get(amount_key, ""))
            if date is None or amount is None:
                continue
            label = (source.get(label_key) or source.get("__label")
                     or f"Opération {index}")
            category = categorize(
                label,
                source.get(category_key) or source.get("__category", ""),
                self.learning,
                amount,
                date,
            )
            parsed.append({
                "date": date,
                "amount": amount,
                "label": label,
                "category": category,
                "account": source.get("__account", "?"),
                "space": source.get("__space", ""),
                "type": source.get("Type", ""),
                "reference": source.get("Payment Reference", "").strip(),
                "balance": parse_amount(source.get("Solde (2)", "")),
                "internal": bool(source.get("__internal")),
                "reason": "automatique (N26)" if source.get("__internal") else "",
            })

        if not parsed:
            messagebox.showerror("Aucune ligne valide", "Aucune ligne n’a pu être interprétée. Vérifiez les formats de date et montant.")
            return
        mark_account_transfers(parsed)
        link_envelope_payments(parsed, read_learning_file(), self.learning)
        apply_internal_choices(parsed, read_learning_file())
        try:
            periods = assign_periods(
                parsed,
                self.period_trigger_settings,
            )
        except ValueError as exc:
            messagebox.showerror("Déclencheur introuvable", str(exc))
            return

        for period in periods:
            for row in parsed:
                if row.get("period") == period["key"]:
                    row["period_start"] = period["start"]
                    row["period_end"] = period["end"]

        self.internal_rows = [row for row in parsed if row["internal"]]
        self.rows = [row for row in parsed if not row["internal"]]
        apply_category_hierarchy(
            self.rows,
            self.learning.get("category_hierarchy", {}),
        )
        self.period_labels = {period["key"]: period["label"] for period in periods}
        labels = [period["label"] for period in reversed(periods)]
        self.month_combo["values"] = labels
        self.month_var.set(labels[0])
        self.status.set(
            f"{len(self.rows)} opérations sur {len(periods)} périodes, "
            f"{len(self.internal_rows)} mouvements internes exclus."
        )
        self.refresh()
        self.refresh_unknown_operations()
        self.refresh_category_choices()
        self.refresh_period_trigger_menu()

    def set_internal(self, rows: list[dict], internal: bool, rule: bool = False) -> None:
        try:
            data = read_learning_file()
            operations = data.get("internal_operations", {})
            labels = set(data.get("internal_labels", []))
            for row in rows:
                if rule:
                    labels.add(normalize_label(row["label"]))
                    operations.pop(internal_key(row), None)
                else:
                    operations[internal_key(row)] = internal
            save_learning({"internal_operations": operations,
                           "internal_labels": sorted(labels)})
        except (OSError, ValueError) as exc:
            messagebox.showerror("Sauvegarde impossible", str(exc))
            return
        month = self.month_var.get()
        self.learn_category_var.set("")
        self.analyze()
        if month in self.period_labels.values():
            self.month_var.set(month)
            self.refresh()
            self.refresh_unknown_operations()

    def mark_analysis_internal(self) -> None:
        row = self.category_operation_options.get(self.category_operation_var.get())
        if row is not None:
            self.set_internal([row], True)

    def toggle_internal_section(self) -> None:
        if self.internal_frame.winfo_ismapped():
            self.internal_frame.pack_forget()
            self.internal_button.configure(text="▶ Mouvements internes")
        else:
            self.internal_frame.pack(before=self.output_frame, fill="x", pady=(0, 14))
            self.internal_button.configure(text="▼ Mouvements internes")
            self.refresh_internal()

    def refresh_internal(self) -> None:
        self.internal_tree.delete(*self.internal_tree.get_children())
        self.internal_options = {}
        period_key = self.current_period_key()
        for row in sorted(self.internal_rows, key=lambda r: r["date"], reverse=True):
            if row.get("period") != period_key:
                continue
            item = self.internal_tree.insert("", "end", values=(
                row["date"].strftime("%d/%m/%Y"), euro(row["amount"]),
                tag(row).strip(), row["label"], row.get("reason", "")))
            self.internal_options[item] = row

    def restore_internal(self) -> None:
        rows = [self.internal_options[i] for i in self.internal_tree.selection()]
        if not rows:
            messagebox.showwarning("Opération manquante", "Sélectionnez une opération à rétablir.")
            return
        partners = [r["partner"] for r in rows
                    if r.get("partner") and r["partner"]["internal"] and r["partner"] not in rows]
        if partners and messagebox.askyesno(
                "Virement apparié", "Rétablir aussi l’autre côté du virement ?"):
            rows += partners
        self.set_internal(rows, False)

    def toggle_balances(self) -> None:
        if self.balance_frame.winfo_ismapped():
            self.balance_frame.pack_forget()
            self.balance_button.configure(text="▶ Provisions, Enveloppes et Epargnes")
        else:
            self.balance_frame.pack(before=self.output_frame, fill="x", pady=(0, 14))
            self.balance_button.configure(text="▼ Provisions, Enveloppes et Epargnes")
            self.refresh_balances()

    def refresh_balances(self) -> None:
        tree = self.balance_tree
        tree.delete(*tree.get_children())
        self.balance_posts = {}
        period_key = self.current_period_key()
        if not period_key:
            return
        try:
            config = load_balance_config(period_key)
            if not BALANCE_FILE.exists():
                BALANCE_FILE.write_text(json.dumps(config, ensure_ascii=False, indent=2),
                                        encoding="utf-8")
            data = compute_balances(self.rows + self.internal_rows, period_key, config,
                                    self.learning.get("category_hierarchy", {}))
        except (OSError, ValueError, KeyError, IndexError) as exc:
            self.balance_info.set(f"Provisions, Enveloppes et Epargnes indisponibles : {exc}")
            return
        for account, title in (("PR", "Provisions PR"), ("N26", "Enveloppes N26"),
                               ("Épargne", "Épargne")):
            posts = [p for p in data["posts"] if p["compte"] == account
                     and not (account == "N26" and p["nom"] in config.get("masques", []))]
            parent = tree.insert("", "end", text=f"{title} (total)", open=True, values=[
                euro(sum(p[k] for p in posts)) for k in ("debut", "entre", "paye", "reste")])
            for post in posts:
                item = tree.insert(parent, "end", text=post["nom"], values=[
                    euro(post[k]) for k in ("debut", "entre", "paye", "reste")])
                self.balance_posts[item] = post
                for day, amount, label in post["detail"]:
                    tree.insert(item, "end", text=f"{day:%d/%m}  {label}", values=(
                        "", euro(amount) if amount > 0 else "",
                        euro(-amount) if amount < 0 else "", ""))
        hidden = [p for p in data["posts"]
                  if p["compte"] == "N26" and p["nom"] in config.get("masques", [])]
        if hidden:
            parent = tree.insert("", "end", text=f"Enveloppes masquées ({len(hidden)})")
            for post in hidden:
                item = tree.insert(parent, "end", text=post["nom"], values=[
                    euro(post[k]) for k in ("debut", "entre", "paye", "reste")])
                self.balance_posts[item] = post
        if data["outside"]:
            parent = tree.insert("", "end", text="Hors provisions (payé du CC ou non rattaché)")
            for r in data["outside"]:
                tree.insert(parent, "end", text=f"{tag(r)}{r['label']}",
                            values=("", "", euro(-r["amount"]), ""))
        total = sum(p["reste"] for p in data["posts"] if p["compte"] == "PR")
        latest = self.month_var.get().endswith("(en cours)")
        if latest and data["balance"] is not None:
            self.balance_info.set(f"Solde PR selon le CSV : {euro(data['balance'])} · "
                                  f"non réparti : {euro(data['balance'] - total)}")
        else:
            self.balance_info.set(f"Total des provisions PR : {euro(total)}")

    def on_balance_selected(self, event=None) -> None:
        post = self.balance_posts.get(self.balance_tree.focus())
        if post:
            self.balance_vars["depart"].set(str(post["depart"]))
            self.balance_vars["date"].set(post["date"])
            self.balance_vars["virement"].set(str(post.get("virement", 0)))
            self.balance_vars["mois"].set("")
            self.balance_vars["correction"].set("")

    def toggle_envelope(self) -> None:
        post = self.balance_posts.get(self.balance_tree.focus())
        if not post or post["compte"] != "N26":
            messagebox.showwarning("Enveloppe manquante", "Sélectionnez une enveloppe N26.")
            return
        try:
            config = load_balance_config(self.current_period_key())
            hidden = set(config.get("masques", []))
            hidden ^= {post["nom"]}  # masque, ou rétablit si déjà masquée
            config["masques"] = sorted(hidden)
            BALANCE_FILE.write_text(json.dumps(config, ensure_ascii=False, indent=2),
                                    encoding="utf-8")
        except (OSError, ValueError) as exc:
            messagebox.showerror("Enregistrement impossible", str(exc))
            return
        self.refresh_balances()

    def save_balance(self) -> None:
        post = self.balance_posts.get(self.balance_tree.focus())
        if not post:
            messagebox.showwarning("Poste manquant", "Sélectionnez un poste (pas un total).")
            return
        values = {key: var.get().strip() for key, var in self.balance_vars.items()}
        try:
            start = self.current_period_key()
            config = load_balance_config(start)
            datetime.strptime(values["date"], "%Y-%m-%d")
            saved = next((p for p in config["postes"] if p["nom"] == post["nom"]
                          and p["compte"] == post["compte"]), None)
            if saved is None:
                saved = {"nom": post["nom"], "compte": post["compte"], "categories": []}
                config["postes"].append(saved)
            saved["depart"] = parse_amount(values["depart"]) or 0
            saved["date"] = values["date"]
            saved["virement"] = parse_amount(values["virement"]) or 0
            reference = datetime.strptime(start, "%Y-%m-%d") + timedelta(days=15)
            if values["mois"]:
                month = config["mois"].setdefault(f"{reference:%Y-%m}", {})
                month[post["nom"]] = parse_amount(values["mois"]) or 0
            fix = parse_amount(values["correction"]) if values["correction"] else 0
            if fix:
                last = max(r["date"] for r in self.rows + self.internal_rows
                           if r.get("period") == start)
                config["corrections"].append(
                    {"nom": post["nom"], "date": f"{last:%Y-%m-%d}", "montant": fix})
            BALANCE_FILE.write_text(json.dumps(config, ensure_ascii=False, indent=2),
                                    encoding="utf-8")
        except (OSError, ValueError, TypeError) as exc:
            messagebox.showerror("Enregistrement impossible", str(exc))
            return
        self.refresh_balances()

    def refresh_unknown_operations(self) -> None:
        period_key = self.current_period_key()
        period_only = self.unknown_period_only_var.get()
        unknown = sorted(
            (
                row
                for row in self.rows
                if row["category"] == UNKNOWN_CATEGORY
                and (not period_only or row.get("period") == period_key)
            ),
            key=lambda row: (row["date"], row["label"], row["amount"]),
            reverse=True,
        )
        self.unknown_options = {
            self.format_unknown_option(row): row
            for row in unknown
        }
        choices = list(self.unknown_options)
        self.unknown_combo["values"] = choices
        if choices:
            self.unknown_var.set(choices[0])
        else:
            self.unknown_var.set("")

    def refresh_category_choices(self) -> None:
        self.category_choices = get_all_categories(self.learning, self.rows)
        self.learn_category_combo["values"] = [INTERNAL_CATEGORY, *self.category_choices]
        self.refresh_category_management()

    def refresh_rule_management(self) -> None:
        rules = permanent_rules(self.learning)
        choices = [
            f"{label}  →  {category}"
            for _, label, category in rules
        ]
        self.rule_options = {
            choice: rule_key
            for choice, (rule_key, _, _) in zip(choices, rules)
        }
        self.rule_combo["values"] = choices
        if choices:
            self.rule_var.set(choices[0])
        else:
            self.rule_var.set("")

        lines = [
            f"{label}  →  {category}"
            for _, label, category in rules
        ]
        self.rule_text.configure(state="normal")
        self.rule_text.delete("1.0", "end")
        self.rule_text.insert(
            "1.0",
            "\n".join(lines) if lines else "Aucune règle permanente.",
        )
        self.rule_text.configure(state="disabled")

    def delete_permanent_rule(self) -> None:
        rule_key = self.rule_options.get(self.rule_var.get())
        if rule_key is None:
            messagebox.showwarning(
                "Règle manquante",
                "Choisissez une règle à supprimer.",
            )
            return
        rule_label = self.rule_var.get()
        if not messagebox.askyesno(
            "Supprimer la règle",
            f"Supprimer « {rule_label} » ?\n"
            "Les opérations concernées redeviendront sans catégorie.",
        ):
            return

        try:
            updated = remove_permanent_rule(self.learning, rule_key)
            save_learning(updated)
        except (OSError, ValueError) as exc:
            messagebox.showerror("Suppression impossible", str(exc))
            return

        self.learning = updated
        rule_key_value = rule_key.split(":", 1)[1]
        for row in self.rows:
            if (
                rule_key.startswith("rule:")
                and (
                    normalize_label(row["label"]) == rule_key_value
                    or merchant_key(row["label"]) == rule_key_value
                )
            ) or (
                rule_key.startswith("merchant:")
                and merchant_key(row["label"]) == rule_key_value
            ) or (
                rule_key.startswith("label:")
                and normalize_label(row["label"]) == rule_key_value
            ):
                row["category"] = UNKNOWN_CATEGORY

        self.refresh()
        self.refresh_unknown_operations()
        self.refresh_category_choices()
        self.refresh_category_analysis()
        self.refresh_rule_management()
        self.status.set("Règle permanente supprimée.")

    def refresh_category_management(self) -> None:
        categories = get_all_categories(self.learning, self.rows)
        self.managed_category_combo["values"] = categories
        self.managed_parent_combo["values"] = ["Aucune", *categories]
        lines = category_hierarchy_lines(self.learning, self.rows)
        self.category_management_text.configure(state="normal")
        self.category_management_text.delete("1.0", "end")
        self.category_management_text.insert(
            "1.0",
            "\n".join(lines) if lines else "Aucune catégorie.",
        )
        self.category_management_text.configure(state="disabled")

    def on_managed_category_selected(self) -> None:
        category = self.managed_category_var.get().strip()
        parent = self.learning.get("category_hierarchy", {}).get(category)
        self.managed_parent_var.set(parent or "Aucune")

    def manage_category(self) -> None:
        category = self.managed_category_var.get().strip()
        parent = self.managed_parent_var.get().strip()
        if not category:
            messagebox.showwarning(
                "Catégorie manquante",
                "Saisissez une catégorie.",
            )
            return
        if parent == "Aucune":
            parent = None
        try:
            updated = set_category_parent(
                self.learning,
                category,
                parent,
            )
            save_learning(updated)
        except (OSError, ValueError) as exc:
            messagebox.showerror("Rangement impossible", str(exc))
            return

        self.learning = updated
        apply_category_hierarchy(
            self.rows,
            self.learning.get("category_hierarchy", {}),
        )
        self.refresh_category_choices()
        self.refresh_category_analysis()
        self.refresh()
        self.status.set(f"Catégorie « {category} » enregistrée.")

    def rename_managed_category(self) -> None:
        old_name = self.managed_category_var.get().strip()
        new_name = self.managed_new_name_var.get().strip()
        if not old_name or not new_name:
            messagebox.showwarning(
                "Noms manquants",
                "Choisissez la catégorie à renommer puis saisissez le nouveau nom.",
            )
            return
        try:
            updated = rename_category(self.learning, old_name, new_name)
            save_learning(updated)
        except (OSError, ValueError) as exc:
            messagebox.showerror("Renommage impossible", str(exc))
            return

        self.learning = updated
        for row in self.rows:
            if row.get("category") == old_name:
                row["category"] = new_name
        apply_category_hierarchy(
            self.rows,
            self.learning.get("category_hierarchy", {}),
        )
        self.managed_category_var.set(new_name)
        self.managed_new_name_var.set("")
        self.managed_parent_var.set(
            self.learning.get("category_hierarchy", {}).get(new_name) or "Aucune"
        )
        self.refresh_category_choices()
        self.refresh_category_analysis()
        self.refresh()
        self.status.set(f"Catégorie renommée : « {old_name} » → « {new_name} ».")

    def remove_category_parent(self) -> None:
        category = self.managed_category_var.get().strip()
        if not category:
            messagebox.showwarning(
                "Catégorie manquante",
                "Choisissez une catégorie.",
            )
            return
        try:
            updated = set_category_parent(self.learning, category, None)
            save_learning(updated)
        except (OSError, ValueError) as exc:
            messagebox.showerror("Modification impossible", str(exc))
            return
        self.learning = updated
        apply_category_hierarchy(
            self.rows,
            self.learning.get("category_hierarchy", {}),
        )
        self.managed_parent_var.set("Aucune")
        self.refresh_category_choices()
        self.refresh_category_analysis()
        self.refresh()
        self.status.set(f"« {category} » est maintenant une catégorie principale.")

    def refresh_category_analysis(self) -> None:
        period_key = self.current_period_key()
        selected = [
            row
            for row in self.rows
            if row.get("period") == period_key
            and row["category"] != UNKNOWN_CATEGORY
        ]
        hierarchy = self.learning.get("category_hierarchy", {})
        categories = sorted(
            {
                row["category"]
                for row in selected
                if (
                    self.show_rank_one_var.get()
                    and row["category"] not in hierarchy
                )
                or (
                    self.show_subcategories_var.get()
                    and row["category"] in hierarchy
                )
            },
            key=str.casefold,
        )
        self.category_analysis_combo["values"] = categories

        current = self.category_analysis_var.get()
        if current not in categories:
            current = categories[0] if categories else ""
            self.category_analysis_var.set(current)

        self.category_relationship_var.set(
            category_relationship(hierarchy, current)
            if current
            else "Sélectionnez une catégorie."
        )

        included_categories = {current} if current else set()
        if current and self.show_subcategories_var.get():
            children = [child for child, p in hierarchy.items() if p == current]
            included_categories.update(children)
        category_amounts = {}
        for row in selected:
            if row["category"] in included_categories:
                category_amounts[row["category"]] = category_amounts.get(row["category"], 0) + row["amount"]
        total = sum(category_amounts.values()) if category_amounts else 0
        sorted_categories = sorted(category_amounts.items(), key=lambda x: x[0].casefold())
        parts = []
        for cat, by_cat in sorted_categories:
            sign = "-" if by_cat < 0 else "+"
            amount_str = f"{abs(by_cat):,.2f}".replace(",", " ").replace(".", ",")
            parts.append(f"{cat}: {sign}{amount_str} €")
        details = ", ".join(parts)
        total_sign = "-" if total < 0 else "+"
        total_str = f"{abs(total):,.2f}".replace(",", " ").replace(".", ",")
        self.category_total_var.set(f"{total_sign}{total_str} € ({details})" if details else f"{total_sign}{total_str} €")

        operations = [
            row
            for row in selected
            if row["category"] == current
        ]
        operations.sort(key=lambda row: (row["date"], row["label"]), reverse=True)
        self.category_operation_options = {}
        operation_choices = []
        occurrence_counts: dict[str, int] = {}
        for row in operations:
            base = self.format_unknown_option(row)
            occurrence = occurrence_counts.get(base, 0) + 1
            occurrence_counts[base] = occurrence
            choice = base if occurrence == 1 else f"{base}  #{occurrence}"
            operation_choices.append(choice)
            self.category_operation_options[choice] = row
        self.category_operation_combo["values"] = operation_choices
        if operation_choices:
            self.category_operation_var.set(operation_choices[0])
        else:
            self.category_operation_var.set("")
        lines = [
            f'{row["date"].strftime("%d/%m/%Y")}  '
            f'{euro(row["amount"])}  '
            f'{tag(row)}{row["label"]}'
            for row in operations
        ]
        self.category_analysis_text.configure(state="normal")
        self.category_analysis_text.delete("1.0", "end")
        self.category_analysis_text.insert(
            "1.0",
            "\n".join(lines) if lines else "Aucune opération pour cette catégorie.",
        )
        self.category_analysis_text.configure(state="disabled")

    def exclude_operation(self) -> None:
        row = self.category_operation_options.get(
            self.category_operation_var.get()
        )
        if row is None:
            messagebox.showwarning(
                "Opération manquante",
                "Choisissez une opération à exclure.",
            )
            return
        if not messagebox.askyesno(
            "Exclure l'opération",
            "Cette opération passera à « À catégoriser » "
            "et réapparaîtra dans la zone 4.",
        ):
            return

        exclusion_key = operation_exclusion_key(
            row["date"],
            row["amount"],
            row["label"],
        )
        updated = {
            "labels": dict(self.learning.get("labels", {})),
            "merchants": dict(self.learning.get("merchants", {})),
            "deleted_categories": list(
                self.learning.get("deleted_categories", [])
            ),
            "category_names": list(
                self.learning.get("category_names", [])
            ),
            "category_hierarchy": dict(
                self.learning.get("category_hierarchy", {})
            ),
            "excluded_operations": sorted(
                set(self.learning.get("excluded_operations", []))
                | {exclusion_key}
            ),
            "operation_categories": dict(
                self.learning.get("operation_categories", {})
            ),
            "period_trigger_settings": normalize_period_trigger_settings(
                self.learning.get("period_trigger_settings")
            ),
        }
        try:
            save_learning(updated)
        except OSError as exc:
            messagebox.showerror(
                "Sauvegarde impossible",
                f"Impossible d’enregistrer l’exclusion : {exc}",
            )
            return

        self.learning = updated
        row["category"] = UNKNOWN_CATEGORY
        self.refresh()
        self.refresh_unknown_operations()
        self.refresh_category_choices()
        self.refresh_category_analysis()
        self.status.set("Opération exclue de sa catégorie.")

    def current_period_key(self) -> str:
        period_label = self.month_var.get()
        return next(
            (
                key
                for key, label in self.period_labels.items()
                if label == period_label
            ),
            "",
        )

    def delete_category(self) -> None:
        category = self.managed_category_var.get().strip()
        if not category:
            messagebox.showwarning(
                "Catégorie manquante",
                "Choisissez une catégorie à supprimer.",
            )
            return
        if not messagebox.askyesno(
            "Supprimer la catégorie",
            f"Supprimer « {category} » ? Toutes les opérations associées "
            "reviendront à « À catégoriser ».",
        ):
            return

        updated = remove_category(self.learning, category)
        try:
            save_learning(updated)
        except OSError as exc:
            messagebox.showerror(
                "Sauvegarde impossible",
                f"Impossible d’enregistrer la suppression : {exc}",
            )
            return
        self.learning = updated
        apply_category_hierarchy(
            self.rows,
            self.learning.get("category_hierarchy", {}),
        )
        for row in self.rows:
            if row["category"] == category:
                row["category"] = UNKNOWN_CATEGORY

        self.managed_category_var.set("")
        self.managed_parent_var.set("Aucune")
        self.refresh()
        self.refresh_unknown_operations()
        self.refresh_category_choices()
        self.refresh_category_analysis()
        self.status.set(f"Catégorie « {category} » supprimée.")

    def on_category_typed(self, event: tk.Event) -> None:
        if event.keysym in {
            "Alt_L", "Alt_R", "Control_L", "Control_R",
            "Shift_L", "Shift_R", "Caps_Lock", "Escape",
            "Left", "Right", "Up", "Down", "Home", "End",
        }:
            return

        typed = self.learn_category_var.get()
        choices = filter_categories(
            self.category_choices,
            typed,
        )
        self.learn_category_combo["values"] = choices
        if choices:
            self.learn_category_combo.event_generate("<Down>")

    @staticmethod
    def format_unknown_option(row: dict) -> str:
        return (
            f'{row["date"].strftime("%d/%m/%Y")}  '
            f'{euro(row["amount"])}  '
            f'{tag(row)}{row["label"]}'
        )

    def learn_category(self) -> None:
        selected = self.unknown_options.get(self.unknown_var.get())
        if selected is None:
            messagebox.showwarning(
                "Opération manquante",
                "Choisissez une opération inconnue.",
            )
            return
        label = selected["label"]
        category = self.learn_category_var.get().strip()
        if not label or not category:
            messagebox.showwarning(
                "Informations manquantes",
                "Choisissez une opération inconnue et saisissez une catégorie.",
            )
            return
        if category.casefold() == INTERNAL_CATEGORY.casefold():
            self.set_internal([selected], True, rule=True)
            return

        normalized = normalize_label(label)
        merchant = merchant_key(label)
        selected_exclusion_key = operation_exclusion_key(
            selected["date"],
            selected["amount"],
            label,
        )
        updated = {
            "labels": dict(self.learning["labels"]),
            "merchants": dict(self.learning["merchants"]),
            "excluded_operations": [
                key
                for key in self.learning.get("excluded_operations", [])
                if key != selected_exclusion_key
            ],
            "operation_categories": dict(
                self.learning.get("operation_categories", {})
            ),
            "period_trigger_settings": normalize_period_trigger_settings(
                self.learning.get("period_trigger_settings")
            ),
            "deleted_categories": [
                deleted
                for deleted in self.learning.get("deleted_categories", [])
                if deleted.casefold() != category.casefold()
            ],
            "category_names": list(self.learning.get("category_names", [])),
            "category_hierarchy": dict(
                self.learning.get("category_hierarchy", {})
            ),
        }
        updated["labels"][normalized] = category
        if merchant:
            updated["merchants"][merchant] = category
        updated["category_names"] = sorted(
            set(updated["category_names"]) | {category},
            key=str.casefold,
        )
        try:
            save_learning(updated)
        except OSError as exc:
            messagebox.showerror(
                "Sauvegarde impossible",
                f"Impossible d’enregistrer la catégorie : {exc}",
            )
            return
        self.learning = updated

        for row in self.rows:
            if (
                normalize_label(row["label"]) == normalized
                or (merchant and merchant_key(row["label"]) == merchant)
            ):
                row["category"] = category
        self.learn_category_var.set("")
        self.refresh()
        self.refresh_unknown_operations()
        self.refresh_category_choices()
        self.refresh_category_analysis()
        self.status.set(f"Catégorie « {category} » enregistrée pour « {label} ».")

    def categorize_one_operation(self) -> None:
        selected = self.unknown_options.get(self.unknown_var.get())
        category = self.learn_category_var.get().strip()
        if selected is None:
            messagebox.showwarning(
                "Opération manquante",
                "Choisissez une opération inconnue.",
            )
            return
        if not category:
            messagebox.showwarning(
                "Catégorie manquante",
                "Saisissez une catégorie.",
            )
            return
        if category.casefold() == INTERNAL_CATEGORY.casefold():
            self.set_internal([selected], True, rule=False)
            return

        selected["category"] = category
        operation_key = operation_category_key(
            selected["date"],
            selected["amount"],
            selected["label"],
        )
        selected_exclusion_key = operation_exclusion_key(
            selected["date"],
            selected["amount"],
            selected["label"],
        )
        updated = {
            "labels": dict(self.learning.get("labels", {})),
            "merchants": dict(self.learning.get("merchants", {})),
            "excluded_operations": [
                key
                for key in self.learning.get("excluded_operations", [])
                if key != selected_exclusion_key
            ],
            "deleted_categories": list(
                self.learning.get("deleted_categories", [])
            ),
            "category_names": sorted(
                set(self.learning.get("category_names", [])) | {category},
                key=str.casefold,
            ),
            "category_hierarchy": dict(
                self.learning.get("category_hierarchy", {})
            ),
            "operation_categories": dict(
                self.learning.get("operation_categories", {})
            ),
            "period_trigger_settings": normalize_period_trigger_settings(
                self.learning.get("period_trigger_settings")
            ),
        }
        updated["operation_categories"][operation_key] = category
        try:
            save_learning(updated)
        except OSError as exc:
            messagebox.showerror(
                "Sauvegarde impossible",
                f"Impossible d’enregistrer la catégorie : {exc}",
            )
            return
        self.learning = updated

        self.learn_category_var.set("")
        self.refresh()
        self.refresh_unknown_operations()
        self.refresh_category_choices()
        self.refresh_category_analysis()
        self.status.set(
            f"Opération catégorisée uniquement en « {category} »."
        )

    def refresh(self) -> None:
        if not self.rows or not self.month_var.get():
            return
        period_label = self.month_var.get()
        period_key = next(
            (key for key, label in self.period_labels.items() if label == period_label),
            "",
        )
        if not period_key:
            return
        self.refresh_internal()
        self.refresh_balances()
        selected = [row for row in self.rows if row.get("period") == period_key]
        income = sum(row["amount"] for row in selected if row["amount"] > 0)
        expenses = sum(-row["amount"] for row in selected if row["amount"] < 0)
        balance = income - expenses
        categories = defaultdict(float)
        for row in selected:
            if row["amount"] < 0:
                categories[row["category"]] += -row["amount"]
        lines = [
            f"Période : {period_label}",
            f"Dépenses : {euro(expenses)}",
            f"Revenus : {euro(income)}",
            f"Solde : {euro(balance)}",
            "",
            "Dépenses par catégorie :",
        ]
        lines.extend(
            f"{'    ' * depth}• {name} : {euro(value)}"
            for name, value, depth in category_display_entries(
                categories,
                self.learning.get("category_hierarchy", {}),
            )
        )
        income_rows = sorted(
            (row for row in selected if row["amount"] > 0),
            key=lambda item: item["date"],
            reverse=True,
        )
        lines.extend(["", "Revenus détaillés :"])
        lines.extend(
            f"  • {row['date'].strftime('%d/%m/%Y')} — {tag(row)}{row['label']} — {euro(row['amount'])}"
            for row in income_rows
        )
        if not income_rows:
            lines.append("  • Aucun revenu pour cette période.")
        self.summary.configure(state="normal")
        self.summary.delete("1.0", "end")
        self.summary.insert("1.0", "\n".join(lines))
        self.summary.configure(state="disabled")
        self.refresh_category_analysis()

    def visualize_dashboard(self) -> None:
        period_key = self.current_period_key()
        if not self.rows or not period_key:
            messagebox.showwarning("Aucune donnée", "Analysez un CSV et sélectionnez une période.")
            return
        path = self.import_directory / "tableau_de_bord.html"
        try:
            keys = sorted({r["period"] for r in self.rows if r.get("period")}, reverse=True)
            latest = keys[0]
            report = build_monthly_dashboard(
                self.rows + self.internal_rows,
                keys,
                period_key,
                self.period_labels.get(latest, "").endswith("(en cours)"),
                self.learning.get("category_hierarchy", {}),
                self.categories_budgets,
                load_dashboard_config(),
                load_balance_config(latest),
            )
            path.write_text(report, encoding="utf-8")
            subprocess.run(["open", str(path)], check=True, timeout=10)
        except (OSError, ValueError, KeyError, TypeError, re.error, subprocess.SubprocessError) as exc:
            messagebox.showerror("Tableau de bord impossible", str(exc))
            return
        self.status.set(f"Tableau de bord créé : {path}")

    def visualize_html(self) -> None:
        if not self.rows:
            messagebox.showwarning("Aucune donnée", "Analysez d’abord un CSV.")
            return
        period_key = next(
            (key for key, label in self.period_labels.items() if label == self.month_var.get()),
            "",
        )
        if not period_key:
            messagebox.showwarning("Période manquante", "Sélectionnez une période.")
            return
        report = build_report(
            self.rows,
            period_key,
            self.learning.get("category_hierarchy", {}),
            self.categories_budgets,
        )
        generated_at = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        period_start, period_end = self.month_var.get().removesuffix(" (en cours)").split(" → ", 1)
        period_name = (
            f"from-{period_start.replace('/', '-')}"
            f"_to-{period_end.replace('/', '-')}"
            f"_gendate-{generated_at}"
        )
        path = self.import_directory / f"{period_name}.html"
        try:
            path.write_text(report, encoding="utf-8")
        except OSError as exc:
            messagebox.showerror(
                "Création impossible",
                f"Impossible de créer la visualisation : {exc}",
            )
            return
        self.status.set(f"Visualisation créée : {path}")
        try:
            result = subprocess.run(
                ["open", str(path)],
                capture_output=True,
                text=True,
                timeout=10,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            messagebox.showerror(
                "Ouverture impossible",
                f"La visualisation est créée, mais ne peut pas être ouverte : {exc}",
            )
            return
        if result.returncode != 0:
            details = (result.stderr or result.stdout).strip()
            messagebox.showerror(
                "Ouverture impossible",
                details or "macOS n’a pas pu ouvrir la visualisation.",
            )


def main() -> None:
    BudgetApp().mainloop()


if __name__ == "__main__":
    main()
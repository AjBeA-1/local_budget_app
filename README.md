# Budget local — Python

Application de bureau locale pour analyser des opérations bancaires CSV et produire un rapport HTML hors ligne.

## Utilisation

```bash
cd /Users/aurelien/Documents/Workspace/budget-local-python
python3 app.py
```

La fenêtre permet de :

1. choisir un CSV ;
2. associer les colonnes Date, Montant, Libellé et éventuellement Catégorie ;
3. sélectionner un mois et saisir un budget ;
4. exporter un rapport HTML autonome.

La lecture du CSV et la génération du rapport sont entièrement locales. Aucun serveur ni service externe n’est nécessaire.

## Formats pris en charge

- Séparateurs CSV : virgule, point-virgule, tabulation ou pipe
- Dates : `AAAA-MM-JJ`, `JJ/MM/AAAA`, `JJ-MM-AAAA`, `JJ.MM.AAAA`
- Montants : `1234.56`, `1234,56`, `1 234,56`, `1234,56 €`, ou `(1234,56)`

## Format BoursoBank

Le format suivant est pris en charge directement :

```text
"Date Opération";"Date Valeur";Libellé;"Libellé Suggéré";Catégorie;"Catégorie Parente";Solde;Commentaire;"Numéro Compte";"Libellé Compte";Solde;Pointage
```

Dans ce format, `Date Opération` est utilisée comme date, la première colonne `Solde` comme montant de l’opération, `Libellé Suggéré` comme libellé, et `Catégorie` comme catégorie. Les colonnes dupliquées sont automatiquement numérotées (`Solde (2)` pour le solde du compte).

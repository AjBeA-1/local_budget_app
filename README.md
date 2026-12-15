# Budget local — Python

Application de bureau locale pour analyser des opérations bancaires CSV et produire un rapport HTML hors ligne.

## Utilisation

```bash
cd /Users/aurelien/Documents/Workspace/budget-local-python
python3 app.py
```

La fenêtre permet de :

1. sélectionner un dossier contenant les CSV — l’analyse démarre automatiquement ;
2. utiliser **Analyser** uniquement pour relancer l’analyse après une correction des colonnes ;
3. afficher la zone **Colonnes** seulement si une correspondance doit être corrigée ;
4. sélectionner une période ;
5. consulter les revenus détaillés avec leur date et leur montant ;
6. renseigner les catégories inconnues, qui seront mémorisées ;
7. ouvrir une visualisation HTML autonome.

Le dossier par défaut est `Téléchargements/imports operations`. Tous les fichiers `.csv` présents directement dans ce dossier sont lus ensemble. Dès que le dossier est chargé, l’analyse démarre automatiquement. Le bouton **Choisir un dossier…** permet d’utiliser un autre répertoire. Les sous-dossiers ne sont pas parcourus.

Lorsque plusieurs CSV se recouvrent, les opérations identiques sont fusionnées une seule fois. La signature utilise la date, le montant, le libellé, le numéro de compte et le commentaire, sans tenir compte du solde du compte qui peut changer selon l’export.

La zone **2. Colonnes** est masquée par défaut. Le bouton **Afficher les colonnes** permet de la replier ou de la déplier lorsque le format CSV nécessite une correction manuelle.

Dans la section **3. Période budget**, choisissez la période à afficher. Les périodes sont définies par les critères configurables du menu **Critères des périodes**.

Le résumé affiche la liste des revenus de la période sélectionnée avec leur date, leur libellé et leur montant. Le rapport HTML exporté contient également cette liste dans une section dédiée.

Le bouton **Visualisation HTML** crée automatiquement un fichier dans le dossier contenant les CSV. Son nom suit le format `from-25-11-2026_to-14-12-2026_gendate-2026-12-14_13-41-44.html`. La page est ensuite ouverte dans le navigateur par défaut de macOS.

Les périodes ne suivent plus les mois calendaires. Elles commencent à une opération positive correspondant aux critères configurés, puis se terminent juste avant le déclencheur suivant. Par défaut, le déclencheur est une opération positive supérieure à 3000 €, entre le 25 et le 30 inclus. La période la plus récente se termine à la dernière opération disponible.

Le bouton **Critères des périodes** ouvre les réglages du jour de début, du jour de fin et du montant minimum. La liste affiche les opérations correspondantes. Décochez une opération pour l’exclure du découpage ; les périodes sont recalculées immédiatement.

Le bouton **Mettre à jour** en haut à droite télécharge la dernière version depuis GitHub puis redémarre automatiquement l’application. Les catégories apprises dans `learned_categories.json` restent intactes. Le bouton **Fermer** placé juste dessous ferme la fenêtre.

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

## Apprentissage des catégories

Les opérations sans catégorie reconnue apparaissent dans la liste « Opération inconnue ». Choisissez-en une, saisissez une catégorie puis cliquez sur **Apprendre** pour généraliser à toutes les opérations similaires. Cliquez sur **Catégoriser uniquement** pour affecter uniquement cette opération, sans apprendre le libellé pour les prochaines fois.

Chaque opération inconnue affiche sa date, son montant et son libellé afin de faciliter son classement. Le champ reste compact et la liste déroulante conserve les détails complets.

Le champ Catégorie est une liste déroulante éditable : il propose les catégories déjà utilisées ou apprises, mais vous pouvez aussi saisir une nouvelle catégorie. Une nouvelle valeur est ajoutée automatiquement aux choix suivants.

Le bouton **Gérer les catégories** affiche la zone 5. Saisissez une catégorie, choisissez sa catégorie parente ou `Aucune`, puis cliquez sur **Créer / ranger**. Pour renommer, choisissez la catégorie, saisissez le nouveau nom dans **Nouveau nom**, puis cliquez sur **Renommer**. **Retirer du parent** transforme une sous-catégorie en catégorie principale. **Supprimer** retire la catégorie et remet ses opérations à `À catégoriser`. L’arborescence est affichée directement dans la zone.

Le bouton **Règles de catégorisations** affiche les règles permanentes créées par **Apprendre**. Chaque règle montre le libellé reconnu et la catégorie associée. **Supprimer la règle** retire uniquement cette règle ; les opérations concernées redeviennent `À catégoriser`. Les catégorisations ponctuelles ne sont pas supprimées.

Le bouton **Analyser les catégorisations** affiche la zone 6. Choisissez une catégorie pour voir toutes les opérations de la période sélectionnée. **Exclure l'opération** remet uniquement l'opération choisie à `À catégoriser`. La suppression globale d’une catégorie se fait depuis la zone 5.

Dans la zone 6, le champ **Rattachement** affiche les sous-catégories directes d’une catégorie de rang 1, ou le chemin complet jusqu’au rang 1 pour une sous-catégorie.

Pendant la saisie, les suggestions sont filtrées automatiquement. Par exemple, `Voy` propose `Voyages`, sans remplacer votre texte ni déplacer le curseur.

Les catégories sont enregistrées dans `learned_categories.json`, à côté de `app.py`. Elles restent sur votre appareil et sont réutilisées automatiquement lors des prochains CSV. La correspondance retire les dates, numéros de carte et montants pour reconnaître le même marchand malgré les variations de libellé.

Les paiements Auchan, E.Leclerc et Intermarché sont classés en `Alimentation` par défaut. Quand leur montant est exactement entier, ou à +0,01 € / +0,02 € au-dessus d’un entier, ils sont classés en `Carburants` : 71 €, 71,01 € et 71,02 € sont donc considérés comme un plein d’essence. Les montants inférieurs à l’entier, comme 71,99 €, ne sont pas concernés. Aucun montant minimal ou maximal n’est appliqué. Les virements commençant par `Vir ` ne sont pas concernés.

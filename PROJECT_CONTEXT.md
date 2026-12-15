# Budget local — contexte durable du projet

Dernière mise à jour : 2026-12-15

## But du projet

Créer une application locale, sans serveur, pour :

- lire plusieurs exports CSV bancaires ;
- fusionner les fichiers sans compter deux fois les opérations recouvrantes ;
- analyser les opérations par période budgétaire ;
- apprendre et gérer les catégories ;
- afficher les revenus, dépenses, sous-catégories et remboursements ;
- produire une visualisation HTML autonome ;
- conserver les données et les apprentissages sur l'appareil.

La confidentialité est une contrainte centrale :

- les CSV privés ne doivent pas être lus par l'assistant ;
- les tests doivent utiliser uniquement le CSV public fourni par l'utilisateur ;
- les rapports HTML et les montants privés ne doivent pas être lus par l'assistant.

## Architecture technique

Application de bureau monofichier :

- `app.py` contient toute la logique métier, l'interface Tkinter et la génération HTML ;
- `learned_categories.json` contient les apprentissages locaux ;
- `README.md` décrit l'utilisation ;
- `PROJECT_CONTEXT.md` conserve le contexte durable du projet ;
- `.gitignore` exclut les fichiers locaux générés.

Flux principal :

1. Charger tous les CSV d'un dossier ;
2. détecter les colonnes ;
3. fusionner les opérations avec déduplication ;
4. parser les dates et montants ;
5. appliquer les règles permanentes, les catégorisations ponctuelles et les règles automatiques ;
6. construire les périodes budgétaires ;
7. afficher le résumé et les catégories ;
8. générer un rapport HTML autonome.

## Technologies utilisées

- Python 3 ;
- Tkinter pour l'interface de bureau ;
- `csv` pour lire les exports ;
- `json` pour persister les apprentissages ;
- `tkinter.ttk` pour les contrôles ;
- HTML/CSS/JavaScript dans le rapport généré ;
- Git pour versionner le projet ;
- GitHub comme dépôt actuel ;
- GitHub est le dépôt durable actuel.

Aucune dépendance Python externe n'est requise.

## Fichiers et dossiers importants

- `/Users/aurelien/Documents/Workspace/budget-local-python/app.py`
  - application principale ;
  - parsing CSV ;
  - interface Tkinter ;
  - apprentissage ;
  - hiérarchie des catégories ;
  - périodes budgétaires ;
  - génération HTML.
- `/Users/aurelien/Documents/Workspace/budget-local-python/learned_categories.json`
  - données locales d'apprentissage ;
  - règles permanentes ;
  - catégorisations ponctuelles ;
  - exclusions ;
  - hiérarchie des catégories ;
  - fichier sensible à ne pas partager.
- `/Users/aurelien/Documents/Workspace/budget-local-python/README.md`
  - utilisation générale.
- `/Users/aurelien/Documents/Workspace/budget-local-python/PROJECT_CONTEXT.md`
  - mémoire durable du projet.
- `/Users/aurelien/Documents/Workspace/budget-local-python/.gitignore`
  - exclusions locales.
- `/Users/aurelien/Downloads/imports operations`
  - dossier privé des CSV réels ;
  - interdit à l'assistant.
- `/Users/aurelien/Downloads/import operation public`
  - seul dossier CSV autorisé pour les tests de l'assistant.

## Ce qui a déjà été développé

- Import automatique du dossier CSV par défaut ;
- choix d'un autre dossier ;
- lecture de tous les CSV directs du dossier ;
- détection automatique du séparateur ;
- format BoursoBank pris en charge ;
- colonnes dupliquées distinguées ;
- détection automatique des colonnes ;
- zone 2 repliable ;
- analyse automatique au chargement ;
- bouton `Analyser` pour relancer manuellement ;
- fusion des CSV avec déduplication ;
- périodes budgétaires définies par une règle configurable : montant positif minimum et plage de jours ;
- menu **Critères des périodes** avec opérations déclencheuses cochables ;
- sélection de période dans la zone 3 ;
- revenus détaillés ;
- apprentissage permanent par libellé/marchand ;
- catégorisation ponctuelle par date, montant et libellé ;
- exclusion ciblée d'une opération ;
- règles permanentes visibles et supprimables ;
- auto-completion des catégories ;
- gestion des catégories et sous-catégories ;
- filtres Rang 1 / Sous catégories dans la zone d'analyse ;
- affichage du chemin hiérarchique ou des sous-catégories directes ;
- renommage, suppression et déplacement des catégories ;
- protection contre les cycles de hiérarchie ;
- hiérarchie multi-niveaux ;
- règle carburants pour Auchan, E.Leclerc et Intermarché ;
- rapport HTML autonome ;
- création du HTML dans le dossier CSV ;
- nom de fichier avec période et date de génération ;
- ouverture dans le navigateur par défaut macOS ;
- bouton `Mettre à jour` via `git pull --ff-only` ;
- bouton `Fermer` ;
- script exécutable directement ;
- camembert revenus avec couleurs distinctes ;
- camembert dépenses dynamique avec cases à cocher ;
- camembert revenus et dépenses empilés ;
- légende dépenses alignée à droite ;
- branche GitHub `budget-local-python`.

## Ce qui reste à faire

- tester l'application avec le CSV public uniquement ;
- vérifier les dernières modifications HTML dans un navigateur ;
- décider si les règles permanentes doivent être affichées avec le libellé original ou normalisé ;
- améliorer les messages d'erreur de mise à jour ;
- ajouter des tests automatisés plus complets ;
- documenter la procédure de lancement direct `./app.py`.

## Décisions techniques prises

- Pas de dépendance externe pour rester local et simple ;
- Tkinter pour éviter un serveur ou une application web ;
- CSV lus uniquement depuis le dossier choisi ;
- déduplication basée sur date, montant, libellé, numéro de compte et commentaire ;
- le solde du compte n'est pas utilisé pour la déduplication ;
- les périodes commencent à une opération positive correspondant aux critères configurés, pas au mois calendaire ;
- une catégorisation permanente généralise les opérations similaires ;
- une catégorisation ponctuelle utilise une clé date + montant + libellé ;
- une exclusion ciblée est persistante ;
- les catégories peuvent avoir un seul parent mais plusieurs niveaux ;
- les cycles de hiérarchie sont refusés ;
- la suppression d'une catégorie parente détache ses sous-catégories ;
- le rapport HTML est autonome ;
- le rapport est créé dans le dossier CSV sélectionné ;
- le fichier HTML utilise un nom `from-..._to-..._gendate-...html` ;
- le camembert revenus garde les détails pourcentage/montant ;
- le camembert dépenses affiche la catégorie, le pourcentage et le montant ;
- les cases à cocher du camembert dépenses modifient uniquement l'affichage ;
- les catégories `Revenus` et leurs sous-catégories sont exclues de la section textuelle dépenses ;
- les opérations positives de catégorie `Revenus` sont utilisées dans le camembert revenus ;
- les montants privés ne sont jamais lus par l'assistant.

## Problèmes connus

- Le fichier `learned_categories.json` contient des données personnelles locales et ne doit pas être partagé ;
- les anciennes valeurs du fichier peuvent avoir des formats incomplets ;
- le chargement de plusieurs formats CSV dépend de la détection automatique ;
- les noms de catégories sont sensibles à la casse et aux accents ;
- l'application doit être relancée après une mise à jour ;
- le bouton `Mettre à jour` utilise Git et exige un remote `origin` configuré ;
- le dépôt GitLab n'est pas encore configuré ;
- les tests GUI Tkinter doivent être faits sur macOS ;
- les résultats de catégorie peuvent dépendre des règles permanentes déjà enregistrées.

## Règles pour reprendre le projet

Avant toute modification :

1. lire ce fichier ;
2. vérifier `git status` ;
3. ne jamais lire les CSV privés ;
4. utiliser uniquement `/Users/aurelien/Downloads/import operation public` pour les tests ;
5. ne jamais lire les rapports HTML privés ;
6. mettre à jour ce fichier lors d'une étape importante ;
7. valider la syntaxe Python ;
8. committer puis pousser sur GitLab.

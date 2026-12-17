# ADR-0008 — GitHub App en moindre privilège, sans fusion automatique

- **Statut** : Accepté (M0)
- **Date** : 2026-12-17

## Contexte

SpecFlow lit des Issues et des dépôts, crée des branches, des commits et des Pull Requests. Utiliser un jeton personnel (PAT) ou un compte de service avec des droits larges exposerait tous les dépôts de l'organisation en cas de compromission, et ne respecte pas la séparation des responsabilités. Par ailleurs, laisser le système fusionner des PR supprimerait le contrôle humain final.

## Décision

- Utiliser une **GitHub App** installée uniquement sur les dépôts configurés, avec des **jetons d'installation à durée courte** et des **permissions minimales** :
  - `issues: read` (lecture des Issues) ;
  - `contents: write` limité par la politique du dépôt aux branches non protégées (création de branche/commits) ;
  - `pull_requests: write` pour créer des PR uniquement ;
  - aucune permission d'administration, de workflow, de secrets, de fusion.
- **Aucune opération de fusion, d'approbation formelle ou de fermeture automatique de PR** n'est modélisée ni autorisée. La fusion reste une action humaine sur GitHub.
- Les jetons ne sont jamais exposés aux agents ni aux bacs à sable ; ils sont résolus par l'adaptateur via le gestionnaire de secrets.
- Les opérations sont **idempotentes/réconciliables** : nommage déterministe de branche, recherche de PR existante par branche avant création, vérification du dépôt autorisé.
- Les webhooks sont vérifiés par signature ; les dépôts hors installation/config sont refusés.
- Les jetons personnels (PAT) ne sont pas le mode par défaut ; toute exception éventuelle serait temporaire, documentée et auditée.

## Alternatives considérées

1. **Personal Access Token (PAT) d'un compte utilisateur** : facile à mettre en place, mais droits larges, portée utilisateur, rotation manuelle, actions attribuées à une personne. Rejeté par défaut.
2. **GitHub App avec droits larges** : simplifie les cas d'usage mais viole le moindre privilège et augmente l'impact d'une compromission.
3. **Bot user / compte machine** : même problématique de portée et d'identité, moins de granularité que la GitHub App.
4. **Provisionner un PAT par dépôt** : meilleure granularité que (1), mais gestion multi-jetons lourde et toujours plus large qu'une GitHub App.

## Conséquences

**Positives**
- Compromission limitée à l'installation et au dépôt ciblé, pour une durée courte.
- Le contrôle humain final est garanti par construction (aucune permission de fusion).
- Auditabilité : actions attribuées à l'application, identité claire.

**Négatives / risques**
- Mise en place et gestion d'une GitHub App (clé privée, installation, renouvellement des jetons) plus lourdes qu'un PAT.
- Certaines opérations (pousser sur une branche protégée) sont impossibles même si fonctionnellement souhaitées — c'est voulu.
- Nécessite une gestion soignée de la clé privée de l'application dans le gestionnaire de secrets.

## Références

- [`docs/security/threat-model.md`](../security/threat-model.md)
- [`docs/security/governance.md`](../security/governance.md)
- [`ADR-0006`](0006-approbations-humaines-conditionnelles.md)

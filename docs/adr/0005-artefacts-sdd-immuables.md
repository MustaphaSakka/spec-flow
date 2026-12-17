# ADR-0005 — Artefacts SDD immuables, versionnés et traçables par hash

- **Statut** : Accepté (M0)
- **Date** : 2026-12-17

## Contexte

Le SDD impose que la spécification soit la source de vérité et que chaque changement soit attribuable à une version précise d'un document. Si les artefacts sont modifiables en place ou si les approbations ne référencent pas une version exacte, il devient impossible de garantir ce qui a été approuvé, de rejouer une décision ou de tracer exigence → code → test.

## Décision

- Chaque artefact SDD (`PRD`, `Specification`, `ImplementationPlan`, `CodeChange`, `TestEvidence`, `ReviewReport`, `PullRequest`) est un agrégat versionné dont les versions sont **immuables**.
- Chaque version est identifiée par un **hash de contenu SHA-256** (contenu canonique) et un numéro de version ; toute révision crée une nouvelle version avec lien `supersedes`.
- Toute référence inter-module utilise `ArtifactRef = {artifactId, version, contentHash}` ; les approbations et validations sont liées au hash.
- La **lignée** est explicite (`derives_from`, `implements`, `verifies`, `reviews`, `packages`) et vérifiée par des règles automatiques (couverture des exigences, traçabilité).
- Les métadonnées de **provenance** (agent/humain, versions, modèle, invocation, date) sont stockées avec chaque version.
- Métadonnées dans PostgreSQL ; contenus dans un stockage d'objets adressé par hash.

## Alternatives considérées

1. **Documents mutables avec historique applicatif** : simple, mais l'historique est fragile, les approbations ne sont plus liées à un contenu vérifiable, la reproductibilité disparaît.
2. **Stockage uniquement en fichiers Git** : versionnement naturel et diff lisible, mais forte dépendance au dépôt cible, couplage aux branches/workflows Git et difficultés d'accès transactionnel, d'indexation et d'association aux approbations.
3. **Base de données seule (sans stockage objet)** : possible pour de petits artefacts, mais les diffs, logs de preuves et futures pièces jointes alourdissent la base et le sauvegardes ; le port `ContentStore` abstrait le choix.
4. **Git comme source de vérité des versions d'artefacts** : rejeté pour les mêmes raisons que (2), et risque de manipuler le dépôt cible hors du contrôle des branches/PR.

## Conséquences

**Positives**
- Intégrité vérifiable (hash) ; audit et rejeu précis de ce qui a été approuvé.
- Déduplication naturelle des contenus identiques ; base d'une traçabilité complète.
- Découplage entre métadonnées relationnelles et contenus volumineux.

**Négatives / risques**
- Les corrections imposent la création de nouvelles versions (plus de volume, gestion de `supersedes`).
- Une approbation peut devenir obsolète dès qu'une nouvelle version est publiée : le workflow doit gérer l'invalidation et la reprise (complexité maîtrisée par la machine à états).
- Le stockage objet ajoute un composant à exploiter et un risque de désynchronisation métadonnées/contenu → vérification d'intégrité.

## Références

- [`docs/specifications/sdd-lifecycle.md`](../specifications/sdd-lifecycle.md)
- [`docs/domain/domain-model.md`](../domain/domain-model.md)
- [`ADR-0006`](0006-approbations-humaines-conditionnelles.md)

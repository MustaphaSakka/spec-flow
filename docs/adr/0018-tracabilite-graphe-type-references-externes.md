# ADR-0018 — Graphe de traçabilité typé et références externes

- **Statut** : Accepté (M2)
- **Date** : 2026-12-17

## Contexte

Le SDD exige de prouver qu'une exigence a été spécifiée, décidée, découpée en tâches, implémentée et vérifiée par des preuves. Les artefacts concernés appartiennent à des contextes différents (spécification, architecture, planification, code, qualité). Il faut un modèle de traçabilité exploitable automatiquement, vérifiable et sans dupliquer la propriété des objets des autres contextes.

## Décision

- Le moteur maintient un **graphe typé** par `scopeId` dont les nœuds sont :
  - des **éléments internes** extraits déterministiquement : `Requirement` (`REQ-*`), `AcceptanceCriterion` (`AC-*`), `ArchitectureDecision` (`DECISION-*`) ;
  - des **versions d'artefacts** (spécifications, architecture, plan, tâches) ;
  - des **références externes** `ExternalReference` (`CODE_CHANGE`, `TEST`, `EVIDENCE`) identifiées par type, identifiant externe, version et hash, sans copie de contenu métier.
- Les liens `TraceLink` sont typés (`SPECIFIES`, `IMPLEMENTS`, `ADDRESSES`, `DECOMPOSED_INTO`, `IMPLEMENTED_BY`, `VERIFIED_BY`, `EVIDENCED_BY`, `DERIVES_FROM`, `SUPERSEDES`), référencent des versions exactes, sont limités au même scope, sans cycles, append-only (rétractation motivée auditée, pas de suppression).
- Les identifiants d'éléments (`elementKey`) sont stables et uniques dans l'artefact ; les doublons sont rejetés.
- La couverture et les écarts (exigences non couvertes, tâches sans exigence, `chore` justifiée) sont calculés par des requêtes/services déterministes et exposés par des rapports/requêtes applicatives.

## Alternatives considérées

1. **Champs de liens embarqués dans chaque artefact** : simple mais familles de liens rigides, pas de vue globale, difficile à corriger/rétracter ; rejeté comme modèle unique.
2. **Base de graphe dédiée (Neo4j, etc.)** : requêtes de graphe puissantes mais composant supplémentaire hors stratégie PostgreSQL/monolithe ; écarté à ce stade.
3. **Dupliquer CodeChange/Test/Evidence dans le moteur** : contredit la propriété des contextes `code_repository`/`quality_review` ; rejeté au profit des références externes.
4. **Traçabilité générée uniquement à la demande par LLM** : non déterministe et non vérifiable ; rejeté.

## Conséquences

**Positives**
- Traçabilité exploitable automatiquement, requêtable et vérifiable ; frontières de propriété respectées.
- Détection objective des exigences non couvertes et tâches orphelines ; base des portes qualité M3+.
- Liens auditables et corrigeables sans perte d'historique.

**Négatives / risques**
- Volume de liens et coût des requêtes de couverture ; index et révisions de scope nécessaires.
- La correction par rétractation ajoute de la complexité de lecture (filtrer `ACTIVE`).
- Les références externes doivent être résolues/vérifiées avec les contextes externes (contrats à préciser, OQ-19).

## Références

- [`docs/architecture/sdd-engine.md`](../architecture/sdd-engine.md)
- [`docs/specifications/sdd-artifacts.md`](../specifications/sdd-artifacts.md)
- [`ADR-0005`](0005-artefacts-sdd-immuables.md)

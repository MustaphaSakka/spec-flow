# Proposal — M2 : Production SDD Engine

## Why

Le cadrage M0 et le module M1 (ingestion GitHub → `WorkflowRequested.v1`) posent les fondations, mais aucun composant ne porte encore la source de vérité documentaire dont les agents auront besoin : catalogue d'artefacts, cycle de vie versionné, validation déterministe, traçabilité exigence → preuve et gouvernance des approbations. Sans ce moteur, M3+ improviseraient le stockage, la validation et les liens entre artefacts, rendraient les décisions non auditables et mêleraient les responsabilités de spécification, d'approbation humaine et d'orchestration.

M2 définit un **Production SDD Engine** indépendant d'OpenSpec : déterministe pour toutes les décisions de gestion, validation structurelle, versionnement et traçabilité ; les LLM ne peuvent qu'assister l'analyse sémantique sans jamais être seuls responsables d'une décision de conformité.

## What Changes

- Définir le **catalogue canonique d'artefacts** (PRD, Functional Specification, Technical Specification, Architecture Document, Implementation Plan, Task, Validation Report) : rôle, contenu minimal, producteurs autorisés, dépendances, cycle de vie, règles de versionnement et caractère obligatoire/optionnel piloté par profil.
- Fixer un **format canonique déterministe** (JSON canonique, sémantique de hash SHA-256) indépendant des outils, avec schémas JSON Schema 2020-12 versionnés et contrats Pydantic v2 aux frontières.
- Spécifier le **cycle de vie** `DRAFT → VALIDATED → APPROVED → SUPERSEDED`, l'immuabilité des versions approuvées, la création de nouvelles versions, la liaison `supersedes` et la propagation d'obsolescence aux dépendants.
- Définir une **validation à quatre niveaux** : structurelle (déterministe), dépendances/profil (déterministe), métier par jeux de règles versionnés (déterministe), sémantique (analyse LLM consultative + revue humaine si exigée).
- Modéliser la **traçabilité** typée `Requirement → Specification → Architecture Decision → Task → Code Change → Test → Evidence`, avec identifiants stables, liens, règles de couverture, détection des exigences non couvertes et des tâches sans exigence, références externes maîtrisées.
- Définir l'intégration avec **Human Approval** (approbation liée au hash exact, expiration, révocation, réapprobation) sans confondre approbation d'artefact et validation de transition de workflow.
- Spécifier les **contrats d'utilisation par les agents** (commandes et requêtes applicatives, producteurs autorisés, idempotence, concurrence optimiste, provenance obligatoire, interdiction d'écriture directe).
- Poser la persistance PostgreSQL (`specification`), le stockage de contenus adressé par hash via `ContentStorePort`, l'audit/outbox, la sécurité (injection de prompt dans les artefacts, contenu non fiable, contrôle d'accès) et la stratégie de tests.
- Consigner les décisions dans de nouveaux ADR et mettre à jour domaine, architecture, C4, questions ouvertes, roadmap et README.

**Hors périmètre M2** : tout code applicatif, migration, endpoint, orchestrateur, agent, appel LLM ou implémentation du moteur. Le périmètre M1 n'est pas modifié.

## Capabilities

### New Capabilities

Aucune nouvelle capacité : le moteur détaille et étend la capacité existante `specification-management`.

### Modified Capabilities

- `specification-management`: ajout des exigences détaillées du Production SDD Engine (catalogue d'artefacts et profils, format canonique et empreintes, cycle de vie et versionnement, validation déterministe et sémantique consultative, graphe de traçabilité, obsolescence, contrats d'utilisation agents, idempotence/transactionnalité, audit et sécurité). Aucune exigence M0 existante n'est supprimée ou contredite.

## Impact

- OpenSpec : nouvelle proposition `m2-production-sdd-engine` ; delta ajouté à `openspec/specs/specification-management/spec.md`.
- Documentation : nouveau `docs/architecture/sdd-engine.md`, nouveau `docs/specifications/sdd-artifacts.md`, nouveau `docs/roadmap.md` ; mises à jour de `docs/domain/` (bounded contexts, langage ubiquitaire, modèle de domaine), `docs/architecture/` (overview, C4, open-questions), `docs/specifications/` (sdd-lifecycle, requirements), ADR-0015 à ADR-0019 et README.
- Aucun fichier de code M1 modifié ; aucune migration ; aucun endpoint.
- Dépendances ouvertes préalables à l'implémentation : OQ-03 (stockage objet/content store), OQ-04 (identité des approbateurs), OQ-05 (seuils/approbations), OQ-06 (rétention).

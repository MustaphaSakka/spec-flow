# Tasks — M0 : Cadrage architectural de SpecFlow

## 1. Vision, périmètre et exigences

- [x] 1.1 Rédiger `README.md` (vision, objectifs, périmètre, acteurs, cas d'utilisation, stack, statut M0) et vérifier la cohérence avec `proposal.md`
- [x] 1.2 Documenter les exigences fonctionnelles et non fonctionnelles dans `docs/specifications/requirements.md` et vérifier leur traçabilité vers les capacités OpenSpec

## 2. Domaine et bounded contexts

- [x] 2.1 Rédiger `docs/domain/bounded-contexts.md` (contexte métier, six bounded contexts + gouvernance, context map Mermaid, relations)
- [x] 2.2 Rédiger `docs/domain/ubiquitous-language.md` (glossaire du langage ubiquitaire)
- [x] 2.3 Rédiger `docs/domain/domain-model.md` (agrégats, entités, value objects, événements, invariants par contexte)

## 3. Architecture

- [x] 3.1 Rédiger `docs/architecture/overview.md` (modular monolith hexagonal, modules, dépendances, ports/adaptateurs, composition root) avec diagramme des modules
- [x] 3.2 Rédiger `docs/architecture/c4-context.md` et `docs/architecture/c4-container.md` (diagrammes Mermaid C4 niveau 1 et 2)
- [x] 3.3 Rédiger `docs/architecture/c4-component.md` (composants du monolithe et ports/adaptateurs) et un diagramme dynamique Issue → PR
- [x] 3.4 Rédiger `docs/architecture/agents.md` (contrats des 8 agents : entrées, sorties, outils autorisés, limites, invariants)
- [x] 3.5 Rédiger `docs/architecture/open-questions.md` (hypothèses, décisions ouvertes, points à arbitrer)

## 4. Orchestration et workflows

- [x] 4.1 Rédiger `docs/workflows/state-machine.md` (états, transitions autorisées, invariants, diagramme Mermaid, événements)
- [x] 4.2 Rédiger `docs/workflows/execution-and-recovery.md` (persistance, idempotence, erreurs, reprise, suspension, budgets)

## 5. SDD, sécurité et observabilité

- [x] 5.1 Rédiger `docs/specifications/sdd-lifecycle.md` (cycle documentaire, schémas d'artefacts, versionnement, validation, traçabilité)
- [x] 5.2 Rédiger `docs/security/threat-model.md` (modèle de menace STRIDE, prompt injection, secrets, sandbox, GitHub, audit)
- [x] 5.3 Rédiger `docs/security/governance.md` (rôles, politiques d'outils, règles d'approbation, garde-fous)
- [x] 5.4 Rédiger `docs/architecture/observability.md` (traces, métriques, logs, coûts, versionnement des prompts, évaluation)

## 6. ADR et cohérence finale

- [x] 6.1 Rédiger `docs/adr/README.md` et les ADR 0001 à 0011 (contexte, décision, alternatives, conséquences)
- [x] 6.2 Vérifier la cohérence croisée (specs OpenSpec ↔ docs ↔ ADR), les liens et la validité Mermaid, et exécuter `openspec validate m0-architecture-cadrage --strict`
- [x] 6.3 Présenter le bilan des décisions et les points restant à arbitrer ; ne pas démarrer M1 sans validation explicite

## Workflow follow-up

- Revue humaine de la proposition M0 et arbitrage des questions ouvertes.
- Après validation explicite de M0, archiver le changement OpenSpec (`openspec archive m0-architecture-cadrage`).

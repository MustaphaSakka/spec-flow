# Proposal — M0 : Cadrage architectural de SpecFlow

## Why

SpecFlow doit automatiser le cycle de développement logiciel depuis une GitHub Issue jusqu'à une Pull Request en combinant Spec-Driven Development (SDD), agents LLM spécialisés et validations humaines conditionnelles. Aucun socle architectural n'existe encore : sans frontières explicites entre orchestrateur, agents, artefacts et systèmes externes, le système exposerait des risques inacceptables (écritures non contrôlées sur le dépôt, prompt injection, dérives de coût, décisions non traçables) et deviendrait impossible à faire évoluer ou à auditer.

Cette proposition établit le socle architectural **M0 uniquement** (documentation, décisions, frontières, contrats de haut niveau). Elle ne développe ni agents, ni orchestrateur, ni endpoints API, ni code d'application.

## What Changes

- Définir la vision produit, le périmètre, les acteurs, les cas d'utilisation et les exigences fonctionnelles / non fonctionnelles.
- Modéliser le domaine en six bounded contexts (`Workflow`, `Agent Execution`, `Specification`, `Human Approval`, `Code Repository`, `Quality & Review`) avec langage ubiquitaire, agrégats, entités, value objects, événements métier et invariants.
- Définir une architecture hexagonale en **modular monolith** : modules, dépendances autorisées, ports/adaptateurs, contrats d'interaction, frontière orchestrateur ↔ agents.
- Spécifier la machine à états du workflow : états, transitions, suspension/reprise après validation humaine, persistance, idempotence, gestion d'erreurs et reprise.
- Définir les contrats des huit agents (`Product`, `Specification`, `Architecture`, `Planning`, `Coding`, `Testing`, `Review`, `PR`) : entrées, sorties structurées, outils autorisés, limites de responsabilité.
- Définir le cycle documentaire SDD (`Issue → PRD → Specification → Implementation Plan → Code → Tests → Evidence → Pull Request`), le versionnement, la validation et la traçabilité des artefacts.
- Définir sécurité et gouvernance : permissions minimales, isolation d'exécution, règles d'approbation humaine, protections contre la prompt injection, gestion des secrets, garde-fous outils, modèle de menace.
- Définir les besoins d'observabilité et d'évaluation : tracing, métriques, logs, coûts, latence, versionnement des prompts, évaluation qualitative des agents.
- Documenter les décisions dans des ADR et identifier explicitement hypothèses et points restant à arbitrer.

## Capabilities

### New Capabilities

- `workflow-orchestration`: machine à états déterministe pilotant l'exécution d'un workflow Issue → PR, avec persistance, idempotence, reprise et suspension.
- `agent-execution`: invocation contrôlée d'agents spécialisés produisant des sorties structurées via des ports d'outils bornés.
- `specification-management`: cycle SDD, artefacts versionnés et immuables, lignée et traçabilité de l'Issue à la PR.
- `human-approval`: points de validation humaine conditionnels, décisions liées à une version d'artefact et reprise du workflow.
- `code-repository`: intégration GitHub en moindre privilège, espaces de travail isolés, branches et Pull Requests sans fusion automatique.
- `quality-review`: collecte de preuves de tests, revue de code et portes qualité bloquantes.
- `governance-security`: politiques d'outils, isolation d'exécution, gestion des secrets, défense contre la prompt injection et audit.
- `observability-evaluation`: tracing distribué, métriques, coûts, latence, versionnement des prompts et évaluation des agents.

### Modified Capabilities

Aucune (greenfield).

## Impact

- Création de la documentation : `README.md`, `docs/architecture/`, `docs/domain/`, `docs/workflows/`, `docs/security/`, `docs/adr/`, `docs/specifications/`.
- Initialisation d'OpenSpec (`openspec/config.yaml`) et de la proposition `m0-architecture-cadrage`.
- Aucun code d'application, aucune API, aucun agent implémenté à ce stade.
- Les capacités ci-dessus deviennent la référence pour les phases M1+ ; elles restent soumises à validation avant toute implémentation.

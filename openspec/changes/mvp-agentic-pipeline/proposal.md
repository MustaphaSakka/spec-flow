# Proposal — SpecFlow MVP : pipeline agentique déterministe (MVP-0 à MVP-5)

## Why

M1 (`github_integration`), M2 (`specification`) et M3.1 (`event_delivery` + `workflow`) fournissent l'ingestion GitHub, le moteur SDD, la livraison fiable d'événements et un orchestrateur déterministe avec leases/fencing/reprise. Aucun agent spécialisé, aucun runtime d'invocation LLM/outillage, aucune workspace Git, aucune sandbox et aucune création de Pull Request n'existent encore, et les états aval du workflow (`TESTING`, `REVIEWING`, `AWAITING_PR_APPROVAL`, `CREATING_PR`, `COMPLETED`) ne sont pas encore pilotés.

La priorité est désormais de livrer un **premier pipeline MVP minimaliste, fiable et testable de bout en bout** : `GitHub Issue → PRD → Spécification → Architecture → Plan → Code → Tests → Review → Pull Request`, en réutilisant les fondations existantes et les 8 agents spécialisés définis initialement. Ce changement formalise exclusivement **MVP-0 (cadrage documentaire et décisions architecturales)** ; aucune implémentation n'est réalisée dans ce changement.

## What Changes

- Formaliser le périmètre du **MVP agentique** et ses invariants : 8 agents spécialisés exacts, orchestrateur central déterministe, exécution séquentielle d'un seul agent à la fois, aucun parallélisme ni communication directe entre agents, aucun agent ne modifie l'état du workflow.
- Définir le **contrat d'exécution commun des agents** (contexte borné, résultat structuré normalisé, statuts, validation avant effet de bord, idempotence d'invocation, traçabilité) et le **mapping explicite des sorties des 8 agents vers les artefacts M2 et les références externes existantes**.
- Définir le **profil SDD versionné `mvp`** permettant une progression séquentielle `PRD → FUNCTIONAL_SPECIFICATION → TECHNICAL_SPECIFICATION / ARCHITECTURE_DOCUMENT → IMPLEMENTATION_PLAN → TASK` sans que les dépendances du profil `standard` bloquent les validations intermédiaires ; les contrats M2 existants ne sont pas modifiés.
- Préciser le **flux séquentiel et les transitions** du pipeline, y compris les déclencheurs par événements M2 pour les artefacts et par résultats structurés d'étape pour `IMPLEMENTING → TESTING → REVIEWING → AWAITING_PR_APPROVAL / CREATING_PR → COMPLETED`.
- Formaliser les **validations humaines** : porte `SPEC` obligatoire, porte `PLAN` obligatoire, porte `PR` activée par défaut et configurable, aucune porte humaine supplémentaire après le PRD (validation M2 suffisante) ; agents et `SYSTEM` ne décident jamais ; MVP-1 avec approbations simulées, MVP-2 avec approbations persistées et CLI opérateur.
- Fixer les règles de **qualité, reprise et limites** : maximum 3 itérations de correction configurables par défaut, escalade à l'épuisement, réutilisation des leases/fencing/retries/idempotence de M3.1, création de PR idempotente, fusion toujours humaine, aucune purge automatique tant que OQ-06 n'est pas arbitrée.
- Cadrer l'**exécution et les intégrations progressives** : MVP-1 agents déterministes simulés ; MVP-3 `LlmGateway` derrière port avec fournisseur configurable et mode fake en CI ; MVP-4 workspace Git et sandbox (prototype conteneur durci non-root, réseau désactivé) ; GitHub App limitée à `contents: write` et `pull_requests: write`, sans fusion.
- Définir l'**observabilité** réutilisant OpenTelemetry (spans d'invocation agent, LLM, outils et sandbox), Langfuse optionnel derrière une abstraction, sans système avancé d'évaluation en MVP-0.
- Documenter les **incréments MVP-0 à MVP-5** avec objectifs, périmètres, critères d'acceptation et dépendances, ainsi que les questions ouvertes conservées.

**Hors périmètre MVP-0** : tout code applicatif, toute migration de base de données, tout nouvel agent ou runtime, tout framework agentique, tout parallélisme, toute API/UI publique, toute modification fonctionnelle M1/M2/M3, tout démarrage de MVP-1, tout archivage automatique. Le changement reste non archivé en attente de revue.

## Capabilities

### New Capabilities

- `mvp-pipeline`: comportement du pipeline MVP séquentiel déterministe (8 agents, progression `Issue → Pull Request`, déclencheurs de transition, portes humaines, limites d'itération, reprise, modes simulé/LLM/outillage et règles d'intégration/observabilité du MVP).

### Modified Capabilities

- `agent-execution`: ajout du roster normatif des 8 agents spécialisés du MVP, de leurs sorties attendues, du contrat de résultat structuré orienté orchestrateur et du mode d'exécution déterministe simulé pour les tests et la CI.
- `specification-management`: ajout du mapping agents → artefacts M2 / références externes et du profil versionné `mvp` de progression séquentielle, sans modification des contrats M2 existants.

## Impact

- Documentation/OpenSpec uniquement : nouveau changement `mvp-agentic-pipeline` (proposal, design, specs delta, tasks), nouvel ADR-0025, mise à jour de `docs/roadmap.md`, `docs/adr/README.md` et `CLAUDE.md`.
- Aucun code, aucune migration, aucune API et aucun agent ne sont modifiés ou créés pendant MVP-0 ; M1, M2 et M3.1 restent inchangés.
- Les spécifications existantes (`docs/architecture/agents.md`, `workflow-orchestration`, `specification-management`, `human-approval`, `code-repository`, `quality-review`, `governance-security`, `observability-evaluation`) restent normatives et sont réutilisées.
- Dépendances ouvertes conservées : fournisseur/modèle LLM (MVP-3), choix définitif workspace/sandbox de production, identité réelle OIDC/GitHub OAuth, budgets tokens/coûts/durées et politique de rétention OQ-06.
- ADR-0024 (`ExpireApprovalBinding`) reste un prérequis additif M2 pour le pont d'approbations réelles en MVP-2.

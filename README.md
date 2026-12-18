# SpecFlow

**Plateforme multi-agent de développement logiciel pilotée par les spécifications (Spec-Driven Development), de la GitHub Issue à la Pull Request.**

> Statut : **M0 — validé et archivé ; M1 — implémenté** (archivage OpenSpec en attente de revue) ; **M2 — Production SDD Engine : implémenté** (revue et archivage OpenSpec en attente) ; **M3 — Workflow Orchestration & Human Approval : M3.1 implémenté et testé** (Event Delivery + Workflow Orchestrator), **M3.2 non démarré** (Human Approval réel, `ExpireApprovalBinding`, ponts SDD) ; **MVP-1 implémenté et testé** (orchestration déterministe avec 8 agents simulés, en attente de revue) ; **MVP-2 implémenté et testé** (approbations humaines persistées minimales, identité locale et CLI opérateur, en attente de revue) ; **MVP-3 implémenté et testé** (4 agents cognitifs via LlmGateway, 4 agents simulés, mode CI déterministe, en attente de revue) ; **MVP-4 implémenté et testé en mode déterministe/synthétique** (workspace Git, sandbox Docker prototype, Coding/Testing réels, Review/PR simulés ; campagne réelle différée) ; **MVP-5 implémenté et testé en mode déterministe avec faux serveur GitHub et dépôt local** (Review/PR réels, proposition liée à l'approbation humaine, GitHub App sortante contrôlée et idempotente, push sans force, aucun merge ; validation réelle GitHub.com opt-in non exécutée).

## Vision

SpecFlow automatise les tâches répétitives du cycle de développement logiciel (analyse d'issue, rédaction de spécification, planification, implémentation, tests, revue, préparation de Pull Request) tout en conservant **trois garanties non négociables** :

1. **La spécification est la source de vérité.** Chaque changement de code découle d'un artefact SDD versionné et validé : `Issue → PRD → Specification → Implementation Plan → Code → Tests → Evidence → Pull Request`.
2. **L'humain garde le contrôle aux points à risque.** Les validations humaines sont conditionnelles, liées à une version précise d'artefact, et la fusion d'une Pull Request reste toujours humaine.
3. **Rien n'est opaque.** Chaque décision, invocation d'agent, appel d'outil, coût et approbation est tracé et auditable.

SpecFlow n'est pas un agent autonome lâché sur un dépôt : c'est un **orchestrateur déterministe** qui encadre des **agents spécialisés** à responsabilités étroites, dans une architecture hexagonale modulaire.

## Objectifs

- Réduire le délai entre une Issue et une Pull Request de qualité, sans sacrifier la revue humaine.
- Rendre les décisions de conception et d'implémentation traçables de bout en bout.
- Appliquer par défaut le moindre privilège, l'isolation d'exécution et la protection contre les injections de prompt.
- Rester simple à opérer : un monolithe modulaire, une base PostgreSQL, des ports/adaptateurs remplaçables.
- Permettre l'évaluation continue de la qualité et du coût des agents.

## Acteurs et cas d'utilisation

| Acteur | Rôle | Cas d'utilisation principaux |
|---|---|---|
| Auteur d'Issue | Décrit un besoin | Ouvrir une Issue traitée par SpecFlow, suivre l'avancement |
| Relecteur / Approbateur | Valide les artefacts aux portes requises | Approuver ou rejeter une spécification, un plan ou une PR ; demander une révision |
| Mainteneur | Possède le dépôt et ses politiques | Configurer dépôts, politiques de risque, portes qualité ; fusionner les PR |
| Opérateur plateforme | Exploite SpecFlow | Surveiller les exécutions, budgets, incidents ; gérer fournisseurs LLM et secrets |
| Auditeur | Contrôle conformité et traçabilité | Consulter la lignée des artefacts, les décisions et le journal d'audit |

**Parcours nominal** : une Issue est reçue → le Product Agent produit un PRD → le Specification Agent produit une spécification → (validation humaine si requise) → l'Architecture Agent analyse l'impact → le Planning Agent produit un plan → (validation humaine si requise) → le Coding Agent implémente dans un espace isolé → le Testing Agent exécute les tests → le Review Agent revoit le diff → (validation humaine si requise) → le PR Agent crée une Pull Request documentée → un humain fusionne.

## Périmètre

**Dans le périmètre M0** : vision produit, exigences, domaine (bounded contexts, agrégats, invariants), architecture hexagonale et diagrammes C4, machine à états et orchestration, contrats d'agents, cycle SDD, sécurité et gouvernance, observabilité et évaluation, ADR, questions ouvertes.

**Hors périmètre M0** : code applicatif, agents, orchestrateur, endpoints API, schémas de base physiques, infrastructure, UI, intégration GitHub réelle.

**Hors périmètre produit v0** : fusion automatique de PR, multi-tenant complet, self-hosted LLM obligatoire, orchestration multi-dépôts simultanée, agents capables de modifier leurs propres politiques.

## Architecture en un coup d'œil

- **Style** : monolithe modulaire en architecture hexagonale (ports/adaptateurs), Python 3.12+, FastAPI en bordure, Pydantic pour les contrats, PostgreSQL comme source de vérité, outbox transactionnel (pas de broker en v0).
- **Modules** : `workflow`, `agent_execution`, `specification`, `human_approval`, `code_repository`, `quality_review`, plus `governance` et `observability`.
- **Agents** : Product, Specification, Architecture, Planning, Coding, Testing, Review, PR — non autonomes, sorties structurées, outils en liste blanche par politique, exécution isolée.
- **Sécurité** : contenu non fiable traité comme données, GitHub App en moindre privilège, secrets hors prompts/artefacts/logs, bac à sable éphémère, audit append-only.
- **Observabilité** : OpenTelemetry + adaptateur Langfuse optionnel, versionnement des prompts, métriques de coût/latence, évaluation des agents.

```
GitHub Issue ──▶ [ Ingestion ] ──▶ Orchestrateur (machine à états durable)
                                      │  ports (dépendances inversées)
                                      ▼
     Agent Runtime : Product → Specification → Architecture → Planning
                     → Coding → Testing → Review → PR  (bac à sable, outils bornés)
                                      │
                                      ▼
     Artefacts SDD versionnés ──▶ Approbations humaines ──▶ Pull Request (jamais fusionnée)
```

## Stack technique et justification

| Choix | Rôle | Justification / alternative écartée |
|---|---|---|
| Python 3.12+ | Langage | Écosystème LLM/outillage riche ; alternative TypeScript écartée pour l'alignement avec les équipes et bibliothèques d'évaluation |
| FastAPI | Bordure HTTP (webhooks, commandes) | Standard, typé, OpenAPI ; aucune API créée en M0 |
| Pydantic | Contrats et validation | Sorties d'agents et artefacts validés par schéma |
| PostgreSQL | Source de vérité, outbox | Transactions, verrous, `SKIP LOCKED`, JSONB ; évite un broker en v0 |
| Architecture hexagonale | Frontières | Domaine isolé des fournisseurs LLM, GitHub, stockage |
| GitHub API (GitHub App) | Dépôts et PR | Permissions minimales, jetons courts ; PAT écarté par défaut |
| LLM providers interchangeables | Cognitif | Port `LlmGateway` + sorties structurées ; pas de framework agentique imposé |
| OpenTelemetry / Langfuse | Observabilité | Standard ouvert + adaptateur LLM optionnel derrière port |
| Pytest | Tests (phases suivantes) | Écosystème de référence |
| GitHub Actions | CI/CD (phases suivantes) | Intégration naturelle ; pas de pipeline défini en M0 |

## Documentation

| Répertoire | Contenu |
|---|---|
| [`docs/specifications/`](docs/specifications/requirements.md) | Exigences, principes et cycle SDD, contrat des artefacts |
| [`docs/domain/`](docs/domain/bounded-contexts.md) | Bounded contexts, langage ubiquitaire, modèle de domaine |
| [`docs/architecture/`](docs/architecture/overview.md) | Architecture cible, C4 (contexte, conteneurs, composants), agents, observabilité, questions ouvertes |
| [`docs/architecture/github-integration.md`](docs/architecture/github-integration.md) | Module M1 d'ingestion GitHub : domaine, ports, contrats, diagrammes de séquence, tests |
| [`docs/architecture/sdd-engine.md`](docs/architecture/sdd-engine.md) | M2 — Production SDD Engine : architecture, agrégats, validation, traçabilité, approbations, contrats agents |
| [`docs/architecture/event-delivery.md`](docs/architecture/event-delivery.md) | M3 — Consommation fiable des outbox M1/M2/M3 : relais, inbox, leases, retry, DLQ, recovery, reconciliation |
| [`docs/architecture/workflow-orchestrator.md`](docs/architecture/workflow-orchestrator.md) | M3 — Workflow Orchestrator déterministe : machine à états, étapes, leases, reprise, relance |
| [`docs/architecture/human-approval.md`](docs/architecture/human-approval.md) | M3 — Human Approval : demandes, décisions, expiration, révocation, intégration SDD |
| [`docs/specifications/sdd-artifacts.md`](docs/specifications/sdd-artifacts.md) | M2 — Catalogue canonique des artefacts SDD, schémas, profils et modes d'approbation |
| [`docs/roadmap.md`](docs/roadmap.md) | Roadmap des milestones et dépendances |
| [`docs/integrations/github-app.md`](docs/integrations/github-app.md) | Configuration GitHub App, permissions, webhooks, signature et rotation des secrets |
| [`docs/workflows/`](docs/workflows/state-machine.md) | Machine à états, transitions, persistance, reprise, idempotence |
| [`docs/security/`](docs/security/threat-model.md) | Modèle de menace, gouvernance, politiques d'approbation |
| [`docs/adr/`](docs/adr/README.md) | Décisions architecturales (contexte, décision, alternatives, conséquences) |
| `openspec/changes/m0-architecture-cadrage/` | Proposition OpenSpec M0, specs de capacités, design, tâches |
| `openspec/config.yaml` | Configuration OpenSpec (langue française, schema `spec-driven`) |

Les diagrammes sont écrits en **Mermaid** (versionnables et relisibles en diff).

## Travailler avec OpenSpec

```bash
openspec status --change m0-architecture-cadrage      # état des artefacts M0
openspec validate m0-architecture-cadrage --strict     # validation des specs
openspec show m0-architecture-cadrage                  # consulter la proposition
```

Workflow : toute évolution ultérieure passe par une proposition OpenSpec (`proposal → specs → design → tasks`), son implémentation, sa vérification puis son archivage mettant à jour `openspec/specs/`.

## Points restant à arbitrer

Les hypothèses et décisions ouvertes sont listées dans [`docs/architecture/open-questions.md`](docs/architecture/open-questions.md) (runtime de sandbox, fournisseurs LLM et résidence des données, authentification des approbateurs, stockage objet, seuils de risque par défaut, plateforme d'évaluation). OQ-08, OQ-09 et OQ-13 sont tranchées en M1 (ADR-0013, ADR-0014) ; OQ-15 est partiellement traité en M3 (relance manuelle ; réactivation GitHub automatique encore ouverte), OQ-16 reste ouverte ; M2 ajoute OQ-17 à OQ-20 ; M3 ajoute OQ-21 à OQ-24. Aucune ne bloque la validation de M0 ; elles devront être tranchées avant les phases concernées.

## M1 — Intégration GitHub

Implémenté conformément à `openspec/changes/m1-github-integration/` :

- Module hexagonal `github_integration` (domaine pur, application, adaptateurs, bootstrap) et endpoint `POST /webhooks/github`.
- Vérification HMAC SHA-256 sur corps brut (rotation de secret), validation Pydantic stricte, activation opt-in par label, registre de dépôts autorisés.
- Idempotence livraison/Issue (contraintes uniques PostgreSQL + verrou consultatif par `delivery_id`), persistance transactionnelle livraison + intake + outbox, contrat `WorkflowRequested.v1`.
- Migrations Alembic (`github_integration`), tests unitaires, HTTP, architecture et intégration PostgreSQL (Testcontainers). Aucun orchestrateur, agent, LLM, dispatcheur d'outbox ni Pull Request.

Commandes de contrôle : `uv run pytest`, `uv run ruff check src tests migrations`, `uv run mypy src`, `uv run lint-imports`, `openspec validate m1-github-integration --strict`.

## M2 — Production SDD Engine (cadrage)

La proposition `openspec/changes/m2-production-sdd-engine/` définit le moteur SDD indépendant d'OpenSpec : catalogue canonique d'artefacts (PRD, Functional/Technical Specification, Architecture Document, Implementation Plan, Task, Validation Report), format JSON canonique et stockage adressé par hash, cycle `DRAFT → VALIDATED → APPROVED → SUPERSEDED`, validation structurelle/dépendances/métier déterministe + analyse sémantique LLM consultative, graphe de traçabilité exigence → preuve, approbations liées au hash via Human Approval, contrats agents avec idempotence/provenance et propagation d'obsolescence.

Documents : [`docs/architecture/sdd-engine.md`](docs/architecture/sdd-engine.md), [`docs/specifications/sdd-artifacts.md`](docs/specifications/sdd-artifacts.md), ADR-0015 à ADR-0019, [`docs/roadmap.md`](docs/roadmap.md). **Aucun code applicatif, migration, endpoint, agent ou orchestrateur n'est inclus dans M2 ; validation M2 requise avant implémentation.**

## M2 — Production SDD Engine (implémentation)

Implémenté dans `src/specflow/specification/` conformément à `openspec/changes/m2-production-sdd-engine/` : canonicalisation `SPEC-CANON-JSON v1` et hash SHA-256 avec séparation de domaine type/schema, catalogue JSON Schema 2020-12 + contrats Pydantic, agrégats `SpecificationScope`, `Artifact` (versions, cycle `DRAFT → VALIDATED → APPROVED → SUPERSEDED`, `ApprovalBinding`), `ValidationReport`, `ExternalReference`, `TraceLink`, validations déterministes + analyse sémantique consultative, graphe de traçabilité/couverture, propagation `STALE`, services applicatifs agents idempotents/concurrence optimiste, persistance PostgreSQL + contenu adressé par hash + outbox + audit chaîné, migration `0002_m2_specification_engine`.

Limites assumées : `Human Approval` n'est pas implémenté (port + adaptateur en mémoire pour tests), stockage objet réel non branché (adaptateur système de fichiers pour dev/test), aucune API HTTP d'administration, aucun agent/orchestrateur. Voir `docs/architecture/sdd-engine.md` §13.

## M3 — Workflow Orchestration & Human Approval (cadrage)

La proposition `openspec/changes/m3-workflow-orchestration-human-approval/` définit : la consommation fiable des outbox M1/M2/M3 (at-least-once, inbox transactionnelle, leases/fencing, retry backoff+jitter, DLQ, recovery, reconciliation), le Workflow Orchestrator déterministe (intake `WorkflowRequested.v1`, unicité active par Issue, machine à états M0, étapes/leases/timeouts, relance manuelle, outbox/audit) et Human Approval autonome (demandes typées artefact/porte de workflow, décisions humaines authentifiées/autorisées, expiration, révocation, politiques/identité par ports, intégration `ApprovalGateway`/pont SDD sans modification M2). Livraison recommandée en deux incréments M3.1 (Event Delivery + Orchestrator, indépendant de Human Approval réel) et M3.2 (Human Approval + intégration, dépendant explicitement de la livraison d'ADR-0024) dans un seul changement OpenSpec. OQ-06 (rétention) reste une décision préalable à la production, sans durée fixée et avec interdiction de toute purge automatique avant politique validée.

Documents : [`docs/architecture/event-delivery.md`](docs/architecture/event-delivery.md), [`workflow-orchestrator.md`](docs/architecture/workflow-orchestrator.md), [`human-approval.md`](docs/architecture/human-approval.md), ADR-0020 à ADR-0024 (ADR-0024 accepté comme exception additive M2), [`docs/roadmap.md`](docs/roadmap.md). **Aucune implémentation, migration, endpoint ou worker n'est inclus dans M3 ; validation M3 requise avant tout développement.**

## M3 — Workflow Orchestration & Human Approval (implémentation M3.1)

M3.1 implémenté dans `src/specflow/event_delivery/` et `src/specflow/workflow/` avec la migration unique `0003_m3_1_eventing_workflow` (schémas `eventing` et `workflow`) :

- **Event Delivery** : relais outbox M1/M2 → inbox par consommateur en transaction partagée, enveloppe normalisée (corrélation `scope_id` M2 prioritaire), `FOR UPDATE SKIP LOCKED`, leases/fencing `lease_epoch`, retry borné backoff+jitter, backoff/plafond/DLQ du relais (`relay_attempts`, transfert `DEAD_LETTERED`/`dead_letters`), DLQ consommateur, rejeu opérateur audité/idempotent lié à `(dead_letter_id, actor_id)` avec audit des refus, recovery des leases expirés, réconciliation/alertes, logs JSON expurgés, métriques et spans OpenTelemetry techniques (`event.relay`, `event.inbox.claim`, `event.consume`).
- **Workflow Orchestrator** : machine à états déterministe (17 états déclarés, périmètre M3.1 réellement atteignable documenté §4 de `workflow-orchestrator.md` : intake → `IMPLEMENTING`, portes spec/plan, escalade/échec/annulation), `WorkflowRun`/`WorkflowStep`/`StepAttempt`, intake `WorkflowRequested.v1` idempotent avec création de scope via le port M2 réel (frontière transactionnelle idempotente documentée), unicité active par Issue (index partiel), réactions aux événements M2 (scope explicite sans `GetArtifact`) avec cache `artifact_scope_index` (1 lecture SDD par artefact), événements `Approval*` synthétiques de test, étapes/leases/timeouts/retries/escalade, ordre de verrouillage `WorkflowRun` puis `WorkflowStep`, commandes humaines `CancelWorkflow`/`RerunWorkflow`/reprise/abandon idempotentes (mainteneur/opérateur uniquement), outbox workflow versionnée et historique `workflow_transitions`.
- **Maintenance** : `MaintenanceRunner` démarré par le runtime (cycle au démarrage + périodique, arrêt propre, verrou anti-chevauchement, erreurs isolées/journalisées, intervalles configurables) déclenchant relais, consommation, recovery des leases/durées et réconciliation.
- **Tests** : unitaires + intégration PostgreSQL/Testcontainers couvrant rollback/crash, leases expirés/fencing, concurrence recovery/finalisation, DLQ/rejeu, backoff relais, maintenance, corrélation `scope_id` sans appel SDD, autorisations, limites et intégration M2 réelle via `InMemoryApprovalGateway`.

M3.1 n'implémente ni `human_approval`, ni `ExpireApprovalBinding`, ni aucun agent/LLM/PR ; aucune purge automatique n'est activée (OQ-06). `WorkflowCompleted` et les états aval `TESTING`/`REVIEWING`/`AWAITING_PR_APPROVAL`/`CREATING_PR`/`COMPLETED` sont réservés aux jalons ultérieurs (aucune complétion PR simulée). La livraison des événements de l'outbox workflow via Event Delivery est reportée au jalon disposant d'un consommateur. Les spans OpenTelemetry sont strictement techniques et séparés de l'observabilité IA/Langfuse (aucune dépendance Langfuse).

## MVP — Pipeline agentique minimal (implémentation MVP-1)

MVP-1 implémente l'orchestration déterministe séquentielle des 8 agents simulés sur `GitHub Issue → PRD → Spécification → Architecture → Plan → Code → Tests → Review → Pull Request`, en réutilisant M1, M2 et M3.1 :

- Module `src/specflow/agent_execution/` : contrats stricts `AgentContext`/`AgentResult` des 8 agents, runtime validant avant effet (span technique OTel `agent.invocation`), agents simulés déterministes scriptables pour la CI ; aucun accès workflow/persistance, aucune décision humaine, aucune communication entre agents.
- Extension `workflow` : contrat `StepExecutionResult` structuré, transitions `IMPLEMENTING → TESTING → REVIEWING → AWAITING_PR_APPROVAL/CREATING_PR → COMPLETED`, corrections bornées (3 par défaut, configurable) avec feedback persisté (`0004_mvp_1_workflow_feedback`), escalade à l'épuisement, garde de chaîne MVP complète avant PR, portes SPEC/PLAN/PR simulées explicitement non-production.
- M2 : profil `mvp` v1 additif, requête `list_artifacts`, aucune modification des profils/contrats existants.
- Bootstrap `src/specflow/bootstrap/mvp.py` et scénario déterministe `run_mvp_scenario` sans LLM, GitHub sortant, sandbox réelle, API/UI ni secret.

Limites assumées : approbations simulées en mémoire (MVP-1), agents sans LLM (MVP-3 hors mode cognitif), revue/PR simulées dans les modes antérieurs et validation réelle GitHub.com non exécutée (MVP-5). Voir `docs/architecture/agents.md` §§6–7 et `docs/architecture/workflow-orchestrator.md`.

## MVP-2 — Approbations humaines persistées (sous-ensemble minimal)

- Bounded context `src/specflow/human_approval/` + schéma `approval` (migration réversible `0005_mvp_2_human_approval`) : demandes `SPEC`/`PLAN`/`PR`, décisions humaines uniques et immuables (`APPROVED`/`REJECTED`), historique d'audit append-only, commandes idempotentes, outbox `ApprovalRequested/Granted/Rejected`, contraintes et triggers PostgreSQL.
- Identité locale configurée par fichier JSON (rôles `maintainer`/`operator`, permissions `approval.read`/`approval.decide` par porte), fail-closed ; `simulated-approver` interdit pour les approbations réelles ; limite documentée : autorisation locale sans OIDC/OAuth.
- Intégration workflow par port `ApprovalPort` et événements : demandes créées à l'entrée des portes, pont SDD `specification.approval_bridge` appliquant `ApplyApprovalDecision` M2, rejets avec feedback/correction, reprise après interruption, refus des artefacts obsolètes, porte PR configurable.
- CLI opérateur minimale (services applicatifs uniquement, sortie JSON) :

```bash
export DATABASE_URL=postgresql+psycopg://...
export SPECFLOW_OPERATORS_FILE=operators.json
export SPECFLOW_OPERATOR_ID=alice
uv run specflow-approvals pending
uv run specflow-approvals show <request-id>
uv run specflow-approvals artifact <request-id>
uv run specflow-approvals approve <request-id> --comment "conforme"
uv run specflow-approvals reject <request-id> --comment "à corriger"
uv run specflow-approvals history --request-id <request-id>
```

Exemple de configuration locale (`operators.json`) : `{"operators": {"alice": {"roles": ["maintainer"], "permissions": ["approval.read", "approval.decide"]}}}`. Ce fichier n'est **pas** un mécanisme d'authentification forte : il définit l'autorisation locale de développement/test (ADR-0026). Limites MVP-2 : pas d'expiration/révocation, pas de `ExpireApprovalBinding`, pas de `four-eyes`/OQ-05, pas d'OIDC/OAuth.

## MVP-3 — Agents cognitifs (Product, Specification, Architecture, Planning)

- **LlmGateway** : port applicatif dans `src/specflow/agent_execution/application/` (messages système/utilisateur, schéma JSON, génération, métadonnées, erreurs normalisées). Adaptateur réel `OpenAICompatibleLlmAdapter` (HTTP `httpx`) configurable par variables d'environnement `SPECFLOW_LLM_*` / `LLM_*` : provider, URL de base, clé API, modèle, mode de sortie structurée, timeouts, retries, budgets et tarifs optionnels. Aucun SDK fournisseur, aucun endpoint/modèle par défaut, aucun secret dans le dépôt. Choix MVP-3 documenté (ADR-0027) : endpoint OpenAI-compatible pour `deepseek-v4.1` via OpenCode Go.
- **Agents cognitifs** : Product, Specification, Architecture et Planning avec prompts versionnés `v1` dans `src/specflow/agent_execution/prompts/`, contrats Pydantic stricts, validation avant persistance M2, statuts `NEEDS_CLARIFICATION`/`REFUSED` distincts des erreurs LLM. Coding/Testing/Review/PR restent simulés. Roster hybride séquentiel activé par `MvpScenarioConfig(agent_mode="cognitive")`.
- **Fiabilité/sécurité** : `ResilientLlmGateway` (timeout, retries bornés pour erreurs transitoires, budgets configurables, spans `llm.chat`), `AgentInvocationMetadata` persistée dans les événements d'étape et la provenance M2, contexte borné avec issue persistée (`workflow_runs.issue_context`, migration `0006_mvp_3_issue_context`) et données `<untrusted_context>`, aucun outil/Git/DB/GitHub.
- **Mode CI déterministe** : `DeterministicLlmGateway` (`deterministic-fake`) exécute le pipeline complet sans réseau ni secret ; le test de contrat réel est séparé et opt-in (`SPECFLOW_LLM_CONTRACT_TEST=1`).

### Lancer le pipeline en mode CI déterministe (sans secret ni réseau)

```bash
SPECFLOW_LLM_MODE=deterministic uv run pytest tests/integration/test_postgres_mvp_3_cognitive_agents.py -q
```

### Lancer le pipeline en mode réel (exemple OpenAI-compatible / DeepSeek via OpenCode Go)

```bash
export SPECFLOW_LLM_MODE=openai_compatible
export SPECFLOW_LLM_PROVIDER_NAME=opencode_go
export SPECFLOW_LLM_BASE_URL="<url-de-base-openai-compatible>"
export SPECFLOW_LLM_API_KEY="<secret-fourni-par-votre-environnement>"
export SPECFLOW_LLM_MODEL="deepseek-v4.1"
export DATABASE_URL="<url-postgresql>"
export SPECFLOW_CONTENT_STORE_PATH=".specflow-content"
# Les approbations humaines SPEC/PLAN/PR restent obligatoires :
# lancer le workflow avec build_persisted_mvp_runtime(MvpScenarioConfig(agent_mode="cognitive")),
# puis décider via `uv run specflow-approvals pending/approve/reject`.
# Test de contrat réel optionnel :
SPECFLOW_LLM_CONTRACT_TEST=1 uv run pytest tests/contract/test_llm_provider_contract.py -q
```

Valeurs par défaut documentées (surchargeables via `SPECFLOW_LLM_*`) : `temperature=0.0`, `max_output_tokens=4096`, `timeout_seconds=30`, `max_attempts=3`, backoff `1s → 30s` avec jitter `0.2`, `max_prompt_characters=48000`, budget durée `60s` ; budgets tokens/coût optionnels (`max_total_tokens`, `max_estimated_cost_usd`) sans seuil métier inventé. Limites MVP-3 : Langfuse non opérationnel/non requis (OTel technique uniquement), aucun outil réel, aucun workspace/sandbox/Git/GitHub/PR réel, Coding/Testing/Review/PR simulés.

## MVP-4 — Coding et Testing réels (workspace Git et sandbox)

- **`code_repository`** (schéma `code_repository`, migration `0007_mvp_4_code_quality`) : registre des dépôts autorisés, workspace isolé par workflow (`<workspace_root>/<workflow_run_id>`), branche `specflow/<workflow-run-id>` créée depuis la branche de base vérifiée, cycle `CREATING→READY→ACTIVE→COMPLETED/FAILED→CLEANUP_PENDING→CLEANED`, commits idempotents et tracés, outils lecture/écriture bornés refusant `.git`/traversées/symlinks. Nettoyage explicite uniquement (aucune purge automatique OQ-06).
- **`quality_review`** : `SandboxPort` + politique de commandes structurées sans shell ; `DockerSandboxAdapter` durci (non-root 65534, rootfs read-only, réseau désactivé par défaut, cap-drop ALL, no-new-privileges, limites CPU/mémoire/PID/tmpfs, bind workspace read-only, aucun socket Docker) et `DeterministicSandboxAdapter` CI scripté. Classification `PASS/FAIL/BLOCKED/ERROR` (code 0 sans marqueur = BLOCKED), preuves hashées `test_runs`/`evidence_bundles` liées au commit, références M2 `TEST`/`EVIDENCE`.
- **Agents réels** : `CodingAgent` (`coding@v1`, boucle d'outils bornée, commit obligatoire, `CODE_CHANGE`) et `TestingAgent` (`testing@v1`, planification sur commandes autorisées uniquement, résultat calculé depuis la sandbox, `TEST`/`EVIDENCE`), prompts dans `src/specflow/agent_execution/prompts/`. Review/PR restent simulés ; aucune PR réelle.
- **Mode CI déterministe** : `MvpScenarioConfig(agent_mode="cognitive", mvp4=Mvp4Config(...))` avec sandbox déterministe, LLM déterministe, dépôt Git synthétique local ; aucun Docker/LLM/réseau externe requis. La boucle `TESTING→IMPLEMENTING` et l'escalade `ITERATIONS_EXHAUSTED` M3.1/MVP-1 sont réutilisées avec preuves conservées.
- **Prérequis pour la validation réelle ultérieure (non exécutée dans cette phase)** : Git installé, PostgreSQL et migrations, Docker disponible, image de test configurée (ex. `SPECFLOW_SANDBOX_TEST_IMAGE`), dépôt local/URL HTTPS enregistré via `RegisteredRepositoryConfig`, politique de commandes autorisées explicite (ex. `pytest` avec marqueur `"passed"`), fournisseur LLM configuré (`SPECFLOW_LLM_*`), identité opérateur (`specflow-approvals`). Test Docker opt-in : `SPECFLOW_SANDBOX_DOCKER_TESTS=1 SPECFLOW_SANDBOX_TEST_IMAGE=<image> uv run pytest tests/integration/test_postgres_mvp_4_execution.py -k docker -q`. Limites prototype : isolation Docker standard (gVisor/microVM non tranchés OQ-01), quota disque du bind read-only dépendant de l'hôte, credentials HTTPS par en-tête éphémère en environnement, aucun Review/PR réel.


## MVP-5 — Review et PR réels, approbation liée et GitHub App contrôlée

- **Review Agent réel** (`review@v1`) et **PR Agent réel** (`pull_request@v1`) : lecture seule, sans outil Git/shell/GitHub, prompts versionnés et contrats stricts ; `APPROVED` exige le SHA exact du commit courant et une preuve `TEST` `PASS` sur ce commit ; la proposition PR cite strictement les artefacts/tâches/tests/preuves du contexte.
- **Rapports de revue persistés** : `quality_review.review_reports` (migration `0008_mvp_5_review_pr_github`), proposition et hash liés au workflow/étape/tentative/commit.
- **Approbation humaine liée** : `human_approval.approval_requests` porte une proposition PR immuable et son `proposal_hash` ; auto-approbation refusée ; toute modification de proposition/workspace invalide l'approbation (`PR_APPROVAL_STALE`) et exige une nouvelle revue/approbation ; rejet → correction existante ; porte PR configurable (`pr_gate_enabled`).
- **GitHub App sortante** : `github_integration` (migration 0008) ajoute JWT RS256, jeton d'installation en cache mémoire, client REST limité (`metadata: read`, `contents: write`, `pull_requests: write`), push contrôlé sans force sur `specflow/<run-id>`, recherche de PR existante, création idempotente et réconciliation (`pull_requests`, `pull_request_events`) ; aucune fusion/fermeture/approbation de PR, aucun secret persisté.
- **Mode CI déterministe** : `MvpScenarioConfig(agent_mode="cognitive", mvp4=Mvp4Config(...), mvp5=Mvp5Config(github=GitHubRuntimeConfig(...)))` avec transport HTTP simulé (`httpx.MockTransport` ou serveur local) et dépôt Git local ; le pipeline E2E crée la PR sans réseau externe ni secret. Configuration réelle via `build_github_runtime_config_from_env()` et `SPECFLOW_GITHUB_*` (voir `docs/integrations/github-app.md` §7). Validation GitHub réelle opt-in : `SPECFLOW_GITHUB_REAL_TESTS=1` + variables explicites, **non exécutée dans cette phase**.

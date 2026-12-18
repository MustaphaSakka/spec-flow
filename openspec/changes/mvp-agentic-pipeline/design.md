# Design — MVP Agentic Pipeline (MVP-0)

## Context

Voir `proposal.md` — Why. L'existant réutilisable est :
- M1 `github_integration` : webhook GitHub → `WorkflowRequested.v1` dans l'outbox, sans client GitHub sortant ;
- M2 `specification` : artefacts versionnés (`PRD`, `FUNCTIONAL_SPECIFICATION`, `TECHNICAL_SPECIFICATION`, `ARCHITECTURE_DOCUMENT`, `IMPLEMENTATION_PLAN`, `TASK`, `VALIDATION_REPORT`), validation, traçabilité et références externes (`CODE_CHANGE`, `TEST`, `EVIDENCE`), approbations liées au hash ;
- M3.1 `event_delivery` : relais outbox/inbox, leases/fencing, retry/DLQ/recovery, maintenance, traces OTel techniques ;
- M3.1 `workflow` : machine à états 17 états, intake, réactions M2/approbation, étapes/leases/retries, commandes, outbox workflow et audit.

Limites actuelles : aucun agent, aucun runtime LLM/outils, aucun workspace/sandbox/PR, `human_approval` absent (M3.2 non démarré), états aval du workflow non atteignables, succès d'étape sans transition aval.

## Goals / Non-Goals

**Goals:**
- Formaliser un MVP minimal, séquentiel et déterministe du parcours `GitHub Issue → Pull Request` via les 8 agents initiaux et un orchestrateur central réutilisant `workflow` M3.1.
- Fixer les contrats d'agents, le mapping vers M2, le profil SDD `mvp`, les portes humaines, les transitions, les limites d'itération, la reprise et les intégrations progressives.
- Découper la livraison en incréments MVP-0 à MVP-5 testables indépendamment.

**Non-Goals:**
- Aucune implémentation ni migration dans MVP-0 ; aucun nouvel agent, framework agentique, orchestration parallèle, plugin générique, API/UI publique, fusion automatique ou purge.
- Aucun moteur d'orchestration parallèle ou concurrent au `workflow` M3.1 ; aucun agent autonome ou communication inter-agents.
- Aucun système avancé d'évaluation des agents, de politiques/risques ou de budgets dans MVP-0.

## Decisions

### D1 — Orchestrateur unique et séquentiel

L'orchestrateur reste le module `workflow` M3.1 (aucun nouveau moteur). Pour chaque `WorkflowRun`, au plus une étape/agent actif à la fois ; aucun parallélisme intra-workflow, aucun fan-out, aucune délégation d'un agent à un autre. L'orchestrateur est seul à décider des transitions, appliquer les reprises/limites et ouvrir les demandes d'approbation. Les agents ne reçoivent qu'un contexte borné et retournent un résultat structuré ; ils n'accèdent ni à la base, ni à l'état workflow, ni directement à GitHub/API.

### D2 — Les 8 agents et le mapping artefacts

Les responsabilités de référence sont celles de `docs/architecture/agents.md`.

| Agent | Sortie / artefact | Propriétaire de persistance | Dépendances amont |
|---|---|---|---|
| Product Agent | `PRD` | M2 (`specification`) | Issue/scope |
| Specification Agent | `FUNCTIONAL_SPECIFICATION` | M2 | `PRD` |
| Architecture Agent | `ARCHITECTURE_DOCUMENT` + `TECHNICAL_SPECIFICATION` | M2 | `FUNCTIONAL_SPECIFICATION` |
| Planning Agent | `IMPLEMENTATION_PLAN` + `TASK` | M2 | `FUNCTIONAL_SPECIFICATION`, `TECHNICAL_SPECIFICATION`/`ARCHITECTURE_DOCUMENT` |
| Coding Agent | `CODE_CHANGE` (branche/commit) en `ExternalReference` | `code_repository` + référence M2 | Plan, spécifications, workspace |
| Testing Agent | `TEST` + `EVIDENCE` (tests exécutés, résultats) | `quality_review` + références M2 | Spécification, plan, commit candidat |
| Review Agent | `REVIEW_REPORT` | `quality_review` (référencé par `EVIDENCE`/traçabilité M2) | Spécification, plan, diff, preuves de tests |
| PR Agent | `PullRequestRecord` + description SDD | `code_repository` (GitHub) | Artefacts, preuves, approbations, branche/commit |

Aucun type d'artefact M2 nouveau n'est introduit : les sorties hors catalogue M2 restent détenues par leurs contextes et référencées via les `ExternalReference` M2 existantes (`CODE_CHANGE`, `TEST`, `EVIDENCE`). Toute extension additive éventuelle de M2 nécessiterait une justification démontrée et un changement dédié.

### D3 — Contrat d'exécution commun des agents

Chaque agent est invoqué via un contrat versionné :
- **Entrée `AgentContext`** : `invocationId`, `workflowRunId`, `stepName`, `attempt`, rôle/prompt versionné, `ArtifactRef` + contenus explicitement fournis, contexte dépôt borné si autorisé, contraintes de politique, locale, budget ; contenus externes délimités comme données non fiables.
- **Sortie `AgentResult`** : `schemaVersion`, `status` normalisé (`OK`, `NEEDS_CLARIFICATION`, `REFUSED`, `FAILED`), résumé, sortie structurée validée par le schéma du contrat (artefact candidat ou références), `questions`, citations, confiance.
- **Résultat d'étape pour l'orchestrateur** : statut normalisé (`SUCCEEDED`, `NEEDS_CLARIFICATION`, `REFUSED`, `TRANSIENT_ERROR`, `PERMANENT_ERROR`, `CANCELLED`), artefact/référence produit ou motif d'erreur exploitable, sans exception fournisseur ni type propre à un LLM/GitHub.
- Toute sortie non conforme au schéma est rejetée **avant tout effet de bord** ; l'orchestrateur applique les retries/erreurs selon sa politique.
- Invocation idempotente par `(workflow_run_id, step_name, attempt)` ; une invocation terminée est réutilisée/rejouée sans second effet.
- Les prompts sont versionnés et immuables (ADR-0011) ; chaque invocation enregistre agent/version, prompt/version, modèle/fournisseur, hashes, outils, tokens/coût, latence et traces.
- `NEEDS_CLARIFICATION`/`REFUSED` ne modifient pas l'état : en MVP, ils sont normalisés et escaladés (`ESCALATED`) avec questions/motifs conservés ; la boucle interactive de clarification reste hors MVP (état `AWAITING_CLARIFICATION` non activé).

### D4 — Flux séquentiel et transitions

| État / étape | Agent | Déclencheur de transition | État suivant |
|---|---|---|---|
| `ANALYZING` / `analyze` | Product | `ArtifactValidated` M2 d'un `PRD` du scope | `SPECIFYING` |
| `SPECIFYING` / `specify` | Specification | `ArtifactValidated` M2 de `FUNCTIONAL_SPECIFICATION` | `AWAITING_SPEC_APPROVAL` (porte obligatoire) |
| `AWAITING_SPEC_APPROVAL` | — | décision humaine `APPROVED` (→ `ArtifactApproved` M2) | `ARCHITECTING` |
| `AWAITING_SPEC_APPROVAL` | — | décision `REJECTED` | `SPECIFYING` |
| `AWAITING_SPEC_APPROVAL` | — | expiration/révocation | `ESCALATED` |
| `ARCHITECTING` / `architect` | Architecture | validation M2 de `ARCHITECTURE_DOCUMENT` **et** `TECHNICAL_SPECIFICATION` du scope | `PLANNING` |
| `PLANNING` / `plan` | Planning | validation M2 de `IMPLEMENTATION_PLAN` (+ `TASK` du plan) | `AWAITING_PLAN_APPROVAL` (porte obligatoire) |
| `AWAITING_PLAN_APPROVAL` | — | décision `APPROVED` → `ArtifactApproved` M2 | `IMPLEMENTING` |
| `AWAITING_PLAN_APPROVAL` | — | décision `REJECTED` | `PLANNING` |
| `AWAITING_PLAN_APPROVAL` | — | expiration/révocation | `ESCALATED` |
| `IMPLEMENTING` / `implement` | Coding | résultat structuré `SUCCEEDED` avec `CODE_CHANGE` (commit/branche) | `TESTING` |
| `TESTING` / `test` | Testing | résultat `SUCCEEDED` (tests obligatoires OK, preuve liée au commit) | `REVIEWING` |
| `TESTING` / `test` | Testing | résultat `FAILED` correctible et itérations < max | `IMPLEMENTING` |
| `TESTING` / `test` | Testing | épuisement des itérations ou erreur permanente | `ESCALATED` ou `FAILED` |
| `REVIEWING` / `review` | Review | résultat `PASS` | `AWAITING_PR_APPROVAL` si porte PR activée, sinon `CREATING_PR` |
| `REVIEWING` / `review` | Review | résultat `CHANGES_REQUESTED` et itérations < max | `IMPLEMENTING` |
| `REVIEWING` / `review` | Review | épuisement / refus policy | `ESCALATED` |
| `AWAITING_PR_APPROVAL` | — | décision humaine `APPROVED` | `CREATING_PR` |
| `AWAITING_PR_APPROVAL` | — | décision `REJECTED` (code → `IMPLEMENTING`, scope → `PLANNING`) | selon motif |
| `AWAITING_PR_APPROVAL` | — | expiration/révocation | `ESCALATED` |
| `CREATING_PR` / `create_pr` | PR | résultat `SUCCEEDED` avec `PullRequestRecord` idempotent | `COMPLETED` (`WorkflowCompleted`) |
| `CREATING_PR` / `create_pr` | PR | erreur permanente ou tentative PR épuisée | `FAILED` |
| tout état non terminal | — | `CancelWorkflow` humain autorisé | `CANCELLED` |

Règles de cohérence :
- Les transitions des étapes `analyze`/`specify`/`architect`/`plan` restent déclenchées par les événements M2 (pas de double transition avec le succès d'étape) ; l'orchestrateur vérifie que les artefacts requis sont validés/frais avant transition.
- Les transitions `IMPLEMENTING`→`COMPLETED` sont déclenchées par le résultat d'étape structuré, appliqué dans la transaction finale de fencing de l'étape (lease/epoch vérifiés).
- Un événement inattendu ou une tentative d'agent de modifier l'état est ignoré/refusé et audité.

### D5 — Profil SDD `mvp` et progression séquentielle

M2 reçoit un profil bâti **versionné `mvp` v1**, additif, sans modifier `minimal`/`standard` ni les contrats existants :
- `optional_types` couvre la chaîne complète du pipeline (`PRD`, `FUNCTIONAL_SPECIFICATION`, `TECHNICAL_SPECIFICATION`, `ARCHITECTURE_DOCUMENT`, `IMPLEMENTATION_PLAN`, `TASK`, `VALIDATION_REPORT`) ;
- `required_types` ne contient pas de types futurs bloquants : la validation d'un artefact intermédiaire n'échoue pas parce que les types des étapes ultérieures n'existent pas encore ;
- la séquence est portée par les `upstream_refs` explicites des artefacts et les gardes d'étapes du workflow ; M2 continue de vérifier l'existence, le scope, la version et le hash des références amont ;
- avant la création de PR, la porte qualité/le workflow vérifient la présence et la cohérence de la chaîne complète (`PRD → FUNCTIONAL_SPECIFICATION → TECHNICAL_SPECIFICATION/ARCHITECTURE_DOCUMENT → IMPLEMENTATION_PLAN → TASK`) et des approbations requises ;
- les artefacts M2 existants et leurs schémas ne sont pas modifiés ; le profil est livré en MVP-1 (pipeline déterministe) et réutilisé en MVP-3.

### D6 — Validations humaines

- Portes **SPEC obligatoire** (`AWAITING_SPEC_APPROVAL`), **PLAN obligatoire** (`AWAITING_PLAN_APPROVAL`), **PR activée par défaut et configurable** (`AWAITING_PR_APPROVAL` ou passage direct à `CREATING_PR` si désactivée).
- **Pas de porte humaine après le PRD** : la validation M2 du PRD suffit à `ANALYZING → SPECIFYING` ; le PRD n'est pas soumis à approbation humaine dans le MVP.
- Les portes SPEC/PLAN ciblent la version/hash exacts de l'artefact (`ARTIFACT`) ; la porte PR cible `WORKFLOW_GATE` avec le hash du manifeste de changement (diff + preuves).
- Décisions : `APPROVED`, `REJECTED` motivé, expiration/révocation ; rejet → révision de l'état prévu ; expiration/révocation → `ESCALATED`.
- **Agents et acteurs `SYSTEM` ne décident jamais** ; seuls des humains authentifiés/autorisés (rôles mainteneur/opérateur) décident.
- **MVP-1** : approbations **simulées** (port/adaptateur de test déterministe) pour valider l'orchestration sans persistance réelle.
- **MVP-2** : approbations **réelles et persistées** (`human_approval` minimal, ADR-0022, périmètre M3.2 ; extension additive M2 `ExpireApprovalBinding` d'ADR-0024 requise pour l'expiration post-approbation), événements outbox/inbox, autorisations, audit et **interface opérateur minimale via CLI** avec identité configurée et rôles explicites ; **pas d'API/UI publique**.

### D7 — Qualité, itérations, reprise et limites

- Boucle de correction `TESTING → IMPLEMENTING` et `REVIEWING → IMPLEMENTING` bornée par un maximum configurable, **3 itérations par défaut** ; au-delà → `ESCALATED` avec motif `ITERATIONS_EXHAUSTED`.
- Épuisement d'un budget (tokens/coût/durée, à préciser avant MVP-3) → `ESCALATED` ; pas d'invocation suivante.
- Réutilisation intégrale des leases, fencing `lease_epoch`, retries/backoff, DLQ/replay, outbox/inbox et maintenance M3.1 ; aucun état d'orchestration en mémoire de processus.
- Invocation d'agent idempotente par `(workflow_run_id, step_name, attempt)` ; résultats persistés avant effet ; reprise sans double transition.
- Workspace Git isolé par workflow, branche déterministe `specflow/<run-id>`, commit référencé, création de PR idempotente (recherche de PR existante par branche avant création), fusion toujours humaine.
- Aucune purge automatique tant qu'OQ-06 n'est pas arbitrée.

### D8 — Exécution progressive, ports et intégrations

- **Modes d'exécution** : `simulated` déterministe (MVP-1 et CI, sans LLM/GitHub sortant/sandbox réelle) ; `llm` via `LlmGateway` (MVP-3, fournisseur configurable, mode fake déterministe en CI) ; outillage réel MVP-4/MVP-5.
- **LlmGateway** : port; adaptateurs fournisseur en périphérie ; prompts versionnés ; aucune dépendance LLM dans le domaine ; fournisseur/modèle réel choisi avant MVP-3 (OQ-02).
- **Workspace/sandbox** : protocole de prototype = conteneur durci non-root, réseau sortant désactivé, limites CPU/mémoire/PID/disque/durée, éphémère, aucun secret d'infrastructure ; choix technique définitif de production à arbitrer avant MVP-4 (OQ-01).
- **GitHub App** : permissions minimales `contents: write` et `pull_requests: write`, aucun droit de fusion/fermeture/approbation; jetons d'installation courts ; opérations idempotentes.
- **Observabilité** : réutiliser OpenTelemetry technique (spans `workflow.transition`, `workflow.step.execute`, `event.*`) et ajouter les spans `agent.invocation`, `llm.chat`, `tool.call`, `sandbox.command`, `github.request` avec les attributs définis dans `docs/architecture/observability.md` ; Langfuse reste optionnel derrière une abstraction, sans bloquer le chemin critique ; pas de système avancé d'évaluation en MVP.
- **Bootstrap** : composition root unifié pour API webhook + worker/maintenance ; CLI opérateur minimale en MVP-2 ; aucune API/UI publique dans le MVP.

### D9 — Incréments

- **MVP-0** : cadrage documentaire (ce changement, ADR-0025, roadmap, CLAUDE.md) — aucun code.
- **MVP-1** : orchestrateur déterministe 8 étapes avec agents simulés (contrats, profil `mvp`, transitions aval, portes simulées, limites) sans LLM/GitHub sortant/sandbox réelle.
- **MVP-2** : approbations humaines persistées (sous-ensemble M3.2 + `ExpireApprovalBinding`, CLI opérateur, événements/audit).
- **MVP-3** : agents cognitifs Product, Specification, Architecture, Planning avec `LlmGateway` réel/fake CI, prompts versionnés, observabilité LLM/Langfuse optionnel.
- **MVP-4** : Coding/Testing, workspace Git, sandbox, exécution de tests et boucle de correction.
- **MVP-5** : Review/PR Agent, création de Pull Request idempotente et complétion `COMPLETED`.

## Risks / Trade-offs

- [Séquentiel plus lent] → Choix assumé pour le MVP : simplicité, déterminisme et débogage ; le parallélisme est explicitement hors périmètre.
- [Mapping M2 partiel : code/tests/revue/PR ne sont pas des artefacts internes M2] → Utiliser les `ExternalReference` existantes et les contextes `code_repository`/`quality_review` ; ne pas étendre M2 sans besoin démontré.
- [Profil `mvp` moins contraignant que `standard`] → La complétude finale est vérifiée par les gardes du workflow et la porte qualité avant PR ; M2 continue de vérifier les références amont.
- [Portes humaines bloquantes] → États durables sans ressource active, reprise par événement, CLI opérateur en MVP-2, expiration/révocation escaladées.
- [Sécurité d'exécution de code/LLM] → Sandbox durci éphémère, politique d'outils par agent, contenus externes non fiables, aucune fusion automatique, pas de secrets dans prompts/logs/traces.
- [Dérive de périmètre] → 8 agents et 6 incréments bornés ; toute extension (nouvel agent, parallélisme, framework agentique, API/UI) nécessite un arbitrage et un changement/ADR dédié.

## Migration Plan

MVP-0 ne modifie ni code ni base. Les incréments suivants livreront leurs migrations Alembic réversibles et leurs tests au moment où ils introduisent les schémas (`agent_execution`, `approval`, `code_repository`, `quality_review`) ; les schémas M1/M2/M3.1 existants ne sont pas modifiés fonctionnellement (seule l'extension additive M2 `ExpireApprovalBinding` d'ADR-0024 est prévue en MVP-2). Retour arrière documentaire de MVP-0 : suppression du changement non archivé, de l'ADR-0025 et des mises à jour roadmap/CLAUDE.md.

## Open Questions

- Fournisseur et modèle LLM réels pour MVP-3 (OQ-02) — à trancher avant MVP-3 ; mode fake déterministe par défaut en CI.
- Choix technique définitif du workspace et de la sandbox pour la production (OQ-01) — prototype conteneur durci en MVP-4, cible production à arbitrer.
- Identité réelle et intégration OIDC/GitHub OAuth (OQ-04) — CLI avec identité configurée en MVP-2, fournisseur réel à arbitrer.
- Budgets tokens, coûts et durées — valeurs et seuils à arbitrer avant MVP-3 ; épuisement → `ESCALATED` par défaut.
- Politique de rétention OQ-06 — aucune durée fixée, aucune purge automatique avant arbitrage.
- Seuils/politiques avancés OQ-05 (risk/four-eyes/etc.) — les portes MVP sont fixes (SPEC/PLAN obligatoires, PR par défaut configurable) ; les seuils avancés restent hors MVP initial.

## Décisions d'implémentation MVP-1

- Profil M2 `mvp` v1 additif (types requis vides, types optionnels = catalogue complet, aucune dépendance amont obligatoire) ; `minimal`/`standard` inchangés ; complétude de chaîne vérifiée par les gardes workflow via la requête additive `list_artifacts`.
- Persistance du feedback de correction dans `workflow.workflow_runs.feedback` (migration réversible `0004_mvp_1_workflow_feedback`) et compteur `iteration_counts["correction"]` ; maximum par défaut 3, configurable via `WorkflowConfig`/`MvpScenarioConfig`.
- Les étapes artefacts restent déclenchées par les événements M2 ; les étapes `implement`/`test`/`review`/`create_pr` sont déclenchées par `StepExecutionResult` dans la transaction de fencing M3.1.
- Les agents ne persistent rien : `SimulatedAgentStepExecutor` traduit les sorties validées en commandes M2 avec clés d'idempotence `(workflow_run_id, step_name, attempt)` et détecte les rejeux par hash de contenu déjà validé.
- Approbations simulées MVP-1 : `SimulatedApprovalProcessor` est un adaptateur de test explicite (identifiant `simulated-approver`, aucune persistance `human_approval`) ; les commandes d'orchestration refusent `AGENT`/`SYSTEM`.
- Bootstrap dédié `src/specflow/bootstrap/mvp.py` et mode CI déterministe sans LLM/GitHub/sandbox/secrets ; aucun outil réel n'est exécuté en MVP-1.

## Décisions d'implémentation MVP-2

- `human_approval` hexagonal et isolé (schéma `approval`, migration réversible `0005_mvp_2_human_approval`) : demandes `PENDING/APPROVED/REJECTED`, décisions uniques et immuables (contrainte + triggers PostgreSQL), historique append-only, commandes idempotentes, outbox `ApprovalRequested/Granted/Rejected`.
- Identité locale configurée par fichier JSON avec rôles `maintainer`/`operator` et permissions `approval.read`/`approval.decide` (ou par porte) ; fail-closed ; `simulated-approver` interdit par domaine/configuration/BD ; autorisation locale sans authentification forte (limite documentée, ADR-0026).
- L'orchestrateur crée les demandes via un port `ApprovalPort` (clé idempotente par porte/version/étape) et reste seul propriétaire de l'état ; `human_approval` ne dépend d'aucun autre contexte ; un pont de composition `specification.approval_bridge` consomme les événements et applique M2 `ApplyApprovalDecision` via un adaptateur `ApprovalGateway` lisant la décision persistée.
- Décision refusée si l'artefact n'est plus courant/validé/frais via `ArtifactStatusPort` ; décisions concurrentes sérialisées par verrou de ligne ; reprise après redémarrage via outbox durable.
- CLI opérateur `specflow-approvals` (JSON, sans API/UI) passant par les services applicatifs uniquement.
- Différé explicitement : `EXPIRED`/`REVOKED`, `ExpireDueApprovals`, `RevokeApproval`, `ExpireApprovalBinding` M2 (ADR-0024), `four-eyes`/OQ-05, OIDC/OAuth (OQ-04).

## Décisions d'implémentation MVP-3

- `LlmGateway` applicatif avec contrats Pydantic stricts, métadonnées d'invocation et erreurs normalisées ; adaptateur réel `OpenAICompatibleLlmAdapter` via `httpx` (chat completions + JSON schema/json_object) configuré exclusivement par `SPECFLOW_LLM_*`/environnement (provider, base URL, clé, modèle, timeouts, retries, budgets, tarifs optionnels) ; aucun SDK fournisseur ni valeur provider/modèle par défaut. Choix MVP-3 documenté : endpoint OpenAI-compatible pour `deepseek-v4.1` via OpenCode Go (ADR-0027). Mode CI déterministe `DeterministicLlmGateway` distinct (`deterministic-fake`), test de contrat réel opt-in.
- Prompts système versionnés `v1` dans `src/specflow/agent_execution/prompts/` chargés par `PromptRegistry` ; aucune duplication dans le code ; métadonnées prompt/provider/model/tokens/latence enregistrées dans `AgentInvocationMetadata`, les événements `StepAttemptRecorded` et la provenance M2.
- Quatre agents cognitifs (`ProductAgent`, `SpecificationAgent`, `ArchitectureAgent`, `PlanningAgent`) avec contrats de sortie Pydantic miroirs des schémas M2 ; sorties validées avant persistance ; `NEEDS_CLARIFICATION`/`REFUSED` distincts des erreurs LLM ; quatre agents simulés conservés ; contexte borné séparant instructions système et données `<untrusted_context>` ; aucun outil/DB/Git/workspace/GitHub.
- Fiabilité : `ResilientLlmGateway` (retries bornés backoff+jitter pour erreurs transitoires seulement, budgets prompt/tokens/coût/durée configurables, spans OTel `llm.chat`), erreurs transitoires propagées comme `TRANSIENT_ERROR` au workflow et erreurs permanentes comme `PERMANENT_ERROR` ; `agent.invocation` enrichi ; Langfuse non opérationnel/non requis.
- Contexte : issue GitHub bornée persistée sur `workflow_runs.issue_context` (migration `0006_mvp_3_issue_context`), contenus d'artefacts M2 chargés via la requête additive `get_artifact_content`, runtime hybride séquentiel activé par `MvpScenarioConfig(agent_mode="cognitive")` sans casser le mode simulé par défaut.

## Décisions d'implémentation MVP-4

- `code_repository` (schéma `code_repository`) : dépôts enregistrés, `repository_workspaces` (cycle `CREATING/READY/ACTIVE/COMPLETED/FAILED/CLEANUP_PENDING/CLEANED`, branche `specflow/<workflow-run-id>`, unicité workflow/branche/chemin), `workspace_commits` idempotents ; migration réversible `0007_mvp_4_code_quality`.
- Git via `CliGitBackend` : args listés sans shell, hooks/config désactivés, branche de base vérifiée, collisions/branches protégées refusées, réconciliation HEAD après interruption ; credential HTTPS éphémère par port/environnement, jamais dans URL/logs/traces.
- `quality_review` : `SandboxPort`, politique versionnée de commandes structurées sans shell, `DockerSandboxAdapter` durci (prototype non production) et `DeterministicSandboxAdapter` CI, `QualityReviewService` classant `PASS/FAIL/BLOCKED/ERROR`, preuves `test_runs`/`evidence_bundles` hashées liées au commit exact ; code 0 sans marqueur = `BLOCKED`.
- Agents `CodingAgent`/`TestingAgent` réels avec prompts `coding@v1`/`testing@v1`, boucles bornées, outils `CodingToolbox`/`TestingToolbox` distincts, `TEST/EVIDENCE/CODE_CHANGE` via M2 existant sans nouveau contrat M2 ; Review/PR simulés.
- Intégration `WorkspaceStepPort` dans l'adaptateur d'étape ; boucle `TESTING→IMPLEMENTING` et escalade M3.1/MVP-1 conservées ; aucune purge automatique (nettoyage explicite).
- Validation : tests déterministes/locaux synthétiques exécutés ; tests Docker réel/LLM réel/dépôt métier préparés (Docker opt-in skippé par défaut) mais hors phase.

## 12. Implémentation MVP-5 — Review/PR réels et GitHub sortant contrôlé

- **Review/PR** : prompts `review@v1`/`pull_request@v1`, contrats stricts, agents lecture seule (`mvp5_agents.py`), contexte enrichi `workspace_diff`/`evidence` toujours dans `<untrusted_context>` avec expurgation des secrets ; `APPROVED` exige le SHA courant et une preuve `TEST` `PASS` sur ce commit ; la proposition PR ne cite que des références présentes dans le contexte.
- **Persistance** : migration réversible `0008_mvp_5_review_pr_github` : `quality_review.review_reports` (rapport, preuves, proposition/hash), `github_integration.pull_requests`/`pull_request_events` (PR idempotente, audit), colonnes de proposition sur `approval.approval_requests` avec contrainte de forme et compatibilité MVP-2, extension du registre GitHub (`push_remote_url`, `pr_enabled`).
- **Approbation liée** : `PullRequestProposal` immuable hashée sha256 ; demande PR créée avec clé incluant le hash ; auto-approbation refusée ; toute modification de proposition/workspace invalide l'approbation (`PR_APPROVAL_STALE`) et revient à `IMPLEMENTING` (transition additive `CREATING_PR → IMPLEMENTING`) ; rejet → correction existante ; gate PR configurable.
- **GitHub sortant** : JWT RS256 sans dépendance externe, jeton d'installation en cache mémoire uniquement, REST limité (permissions `metadata: read`, `contents: write`, `pull_requests: write`, aucun merge), retries/backoff normalisés, push sans force sur `specflow/<run-id>` avec credential éphémère en environnement, recherche distante avant création et réconciliation des réponses ambiguës. Validation réelle GitHub.com opt-in (`SPECFLOW_GITHUB_REAL_TESTS=1`) non exécutée ; E2E validé avec faux serveur GitHub et dépôt local.

# Observabilité et évaluation

Le domaine n'émet aucune dépendance vers un outil d'observabilité : tout passe par le port `Telemetry` / `ObservabilityPort`. OpenTelemetry est le standard d'émission ; Langfuse est un adaptateur spécialisé LLM optionnel.

## 1. Objectifs

- **Débogabilité** : reconstituer un workflow complet, étape par étape, jusqu'aux appels LLM et outils.
- **Maîtrise des coûts** : attribuer tokens, coût et latence à chaque workflow, étape, agent et modèle.
- **Qualité** : versionner prompts/modèles et évaluer les agents hors ligne et en ligne.
- **Sécurité** : logs et traces expurgés, jamais de secrets ni de contenu classifié non autorisé.

## 2. Tracing

### Corrélation
Identifiants portés dans les traces, logs et événements :
- `workflow_run_id` : racine d'une exécution.
- `step_id` / `step_name` / `attempt` : étape et tentative.
- `invocation_id` : invocation d'agent.
- `artifact_id` / `artifact_version` / `content_hash` : versions manipulées.
- `trace_id`, `span_id` (W3C Trace Context) et `correlation_id`.

### Hiérarchie des spans (indicative)

```mermaid
flowchart TB
    W["workflow.run (root)\nworkflow_run_id, repo, issue"] --> S1["workflow.step analyze"]
    S1 --> I1["agent.invocation Product\nagent_version, prompt_version, model"]
    I1 --> L1["llm.chat\nprovider, model, tokens, cost"]
    W --> S2["workflow.step specify"]
    S2 --> I2["agent.invocation Specification"]
    W --> A1["approval.wait\napproval_id, gate, duration"]
    W --> S3["workflow.step implement"]
    S3 --> I3["agent.invocation Coding"]
    I3 --> T1["tool.call repo.write"]
    I3 --> T2["tool.call sandbox.exec"]
    T2 --> C1["sandbox.command\nexit_code, duration"]
    W --> S4["workflow.step testing"]
    S4 --> I4["agent.invocation Testing"]
    W --> S5["workflow.step pr"]
    S5 --> G1["github.request\nendpoint, status, duration"]
```

### Attributs obligatoires
- `workflow.step` : `workflow_run_id`, `step_name`, `attempt`, `state_before`, `state_after`.
- `agent.invocation` : `invocation_id`, `agent_id`, `agent_version`, `prompt_version`, `model`, `input_hashes`, `output_hash`, `status`.
- `llm.chat` : `provider`, `model`, `prompt_version`, `input_tokens`, `output_tokens`, `cost`, `latency_ms`.
- `tool.call` : `tool_name`, `policy_outcome`, `duration_ms`, `status`.
- `sandbox.command` : `image`, `exit_code`, `duration_ms`.
- `github.request` : `operation`, `repository`, `status_code`, `duration_ms`.

**Interdit dans les attributs** : secrets, jetons, contenu intégral de prompts si classifié, PII non nécessaire, contenu de fichiers secrets.

### Exemple de trace (extrait)

```
trace 4bf92f3577b34da6a3ce929d0e0e4736
├─ workflow.run (workflow_run_id=wf_01H..., repo=org/repo, issue=#42)
│  ├─ workflow.step specify (attempt=1, state_before=SPECIFYING, state_after=AWAITING_SPEC_APPROVAL)
│  │  ├─ agent.invocation (agent=specification@1.2.0, prompt=spec-v3, model=...)
│  │  │  └─ llm.chat (input_tokens=..., output_tokens=..., cost=...)
│  ├─ approval.wait (gate=SPEC, approval_id=ap_..., duration_ms=...)
│  ├─ workflow.step implement (attempt=1)
│  │  └─ agent.invocation (agent=coding@1.1.0) ...
│  └─ workflow.step pr (attempt=1)
│     └─ github.request (operation=create-pr, status_code=201)
```

## 3. Métriques

| Métrique | Type | Labels | Usage |
|---|---|---|---|
| `specflow_workflows_total` | Counter | `state`, `repo` | Suivi des workflows et taux de succès/échec |
| `specflow_workflow_duration_seconds` | Histogram | `outcome` | Durée bout en bout |
| `specflow_step_duration_seconds` | Histogram | `step`, `outcome` | Latence par étape |
| `specflow_agent_invocations_total` | Counter | `agent`, `status`, `model` | Fiabilité et tentatives |
| `specflow_agent_retries_total` | Counter | `agent`, `error_type` | Dérive des retries |
| `specflow_llm_tokens_total` | Counter | `agent`, `model`, `direction` | Volume tokens |
| `specflow_llm_cost_total` | Counter | `agent`, `model`, `repo` | Coût cumulé |
| `specflow_workflow_cost` | Histogram | `repo`, `outcome` | Distribution du coût par workflow |
| `specflow_approval_wait_seconds` | Histogram | `gate` | Délai de décision humaine |
| `specflow_approvals_total` | Counter | `gate`, `outcome` | Taux d'approbation/rejet |
| `specflow_gate_failures_total` | Counter | `gate`, `reason` | Qualité et boucle de correction |
| `specflow_tool_calls_denied_total` | Counter | `agent`, `tool` | Signal sécurité |
| `specflow_policy_decisions_total` | Counter | `decision`, `subject` | Gouvernance |
| `specflow_sandbox_duration_seconds` | Histogram | `agent`, `outcome` | Coût d'exécution |
| `specflow_budget_exhausted_total` | Counter | `budget_type` | Dépassements |

Objectifs indicatifs (à affiner) : alerte si coût par workflow > seuil configuré, si taux d'échec d'un agent > 10 %, si appels d'outils refusés anormalement fréquents, si attente d'approbation > SLA définie.

## 4. Logs

- **Structured logging** (JSON) avec `timestamp`, `level`, `event`, `workflow_run_id`, `step_name`, `invocation_id`, `trace_id`, `error_type`.
- **Expurgation** : filtrage systématique des valeurs reconnues comme secrets (jetons, clés, chaînes de connexion), des en-têtes d'autorisation, des PII selon classification.
- **Rétention** : durées différenciées par nature (audit légal longs et immuables ; logs applicatifs plus courts) ; à préciser en M1.
- Les logs d'audit (Governance) sont séparés du logging applicatif : append-only, chaînés par hash, non modifiables.

## 5. Coûts et budgets

- Chaque appel LLM enregistre tokens d'entrée/sortie, modèle, prix appliqué (table de tarifs versionnée) et coût.
- Agrégation par invocation, étape, workflow, agent, modèle, dépôt.
- `BudgetGuard` (workflow) vérifie le budget avant/après invocation et déclenche suspension, escalade ou échec selon politique.
- Les alertes sont émises par le port télémétrie et consommées par l'opérateur (aucun canal imposé en M0).

## 6. Versionnement des prompts et des modèles

- Chaque prompt est identifié par `(name, version)` et son hash de contenu ; il est **immuable**.
- Toute modification crée une nouvelle version ; aucune édition en place.
- Chaque invocation référence `prompt_version`, `agent_version`, `provider`, `model` et paramètres majeurs (`temperature`, `max_tokens`, schéma de sortie).
- Les prompts sont stockés hors du code métier ou dans un registre versionné (dépôt / table immuable), résolu via `PromptRegistry`.
- Un changement de prompt ou de modèle doit être évaluable avant déploiement (§7) et déployable par changement de configuration/politique, pas par modification de code.

## 7. Évaluation des agents

### Hors ligne
- **Jeux de cas de référence** par agent (issues réalistes, diff/revue, spécifications, plans), stockés versionnés.
- **Métriques par agent** :
  - Product / Specification : complétude, clarté, testabilité, couverture des exigences, taux de questions pertinentes.
  - Architecture / Planning : pertinence des impacts, couverture des exigences, faisabilité, précision de l'estimation.
  - Coding : taux de tests passant, taux de constats bloquants, conformité au plan, régressions.
  - Testing : pertinence et qualité des tests, couverture des exigences, absence de résultats inventés.
  - Review : détection de défauts injectés, faux positifs, qualité des justifications.
  - PR : clarté et traçabilité de la description, exactitude des liens.
- **Protocole** : avant tout changement de prompt, de modèle ou de version d'agent, exécuter le jeu de référence et comparer à la version en production ; bloquer ou faire valider par un humain en cas de régression significative.

### En ligne
- Signaux : échecs de tests, constats de revue, rejets d'approbation, reprises humaines, itérations de correction, coût/latence, refus d'outils.
- Ces signaux sont agrégés par `agent_version`, `prompt_version` et `model` pour détecter les dérives.
- Les signaux en ligne ne déclenchent pas de changement automatique de prompt/modèle en v0 : ils informent la décision humaine.

## 8. Adaptateur Langfuse

- **Optionnel** : si activé, l'adaptateur traduit les spans d'invocation LLM vers l'API Langfuse (traces, générations, scores d'évaluation) ; s'il est indisponible, la télémétrie OTel du chemin critique n'est pas bloquée (export asynchrone/best effort).
- **Données** : mêmes règles d'expurgation et de classification que les autres exports ; prompts complets exportés uniquement si la politique le permet.
- **Port** : `ObservabilityPort` + `LlmObservabilityPort`, implémentations `OtelAdapter` et `LangfuseAdapter` interchangeables.

## 9. Implémentation MVP-3

- Spans techniques OTel émis : `agent.invocation` (workflow_run_id, step_name, attempt, invocation_id, agent_name, correlation_id, provider, model, prompt_version, input_tokens, output_tokens, total_tokens, estimated_cost_usd, llm_attempts, latency_ms, status/outcome, error_code) et `llm.chat` (mêmes identifiants de corrélation, provider/modèle, tentative LLM, caractères du prompt, tokens, latence, finish_reason, outcome, error_code, retryable). Aucun contenu de prompt, corps d'issue, artefact ou secret n'est attaché aux spans/logs.
- Langfuse : aucune abstraction Langfuse opérationnelle n'existait avant MVP-3 et aucune dépendance n'a été introduite ; OTel reste l'observabilité technique unique du pipeline. Un adaptateur Langfuse optionnel reste différé derrière un port futur (ADR-0009/ADR-0027).

## 10. Implémentation MVP-4

- Spans ajoutés : `workspace.create`, `workspace.cleanup`, `repository.clone`, `repository.branch.create`, `repository.commit`, `coding.task`, `testing.run`, `testing.result`, `sandbox.execute`, `tool.call` (écriture). Attributs : `workflow_run_id`, `workspace_id`, `repository_id`, `branch_name`, `commit_sha`, `command_id`, `image`, `exit_code`, `duration_ms`, `status`/`outcome`, `error_code`, compteurs/valeurs de hash. Aucun chemin hôte sensible, contenu de fichier, stdout/stderr complet, prompt ou secret n'est attaché aux spans/logs ; les preuves stockent des extraits expurgés et tronqués.


## 11. Implémentation MVP-5

- Spans ajoutés : `review.execute`, `pr.proposal.prepare`, `pr.approval.verify`, `pr.create_or_reconcile`, `github.auth.token`, `github.auth.token.issue`, `github.api.request`, `github.branch.verify`, `github.branch.push`, `github.pr.ensure`. Attributs bornés : workflow/step/tentative, agent, commit SHA, hash de proposition, dépôt, branches, numéro/ID PR GitHub, statut/outcome, code d'erreur, statut HTTP et endpoint REST normalisé.
- Aucun secret, jeton d'installation, clé privée, en-tête Authorization, corps de requête/réponse, titre/description de PR ni contenu d'artefact dans les spans ou logs ; les journaux structurés masquent en outre les clés sensibles. Les erreurs GitHub sont normalisées en codes stables.

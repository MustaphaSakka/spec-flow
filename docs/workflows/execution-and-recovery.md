# Exécution, persistance, erreurs et reprise

> **M3** : la stratégie commune de consommation fiable des outbox (relais, inbox, leases, retry, DLQ, recovery, reconciliation, scénarios de panne 1–10) est détaillée dans [`event-delivery.md`](../architecture/event-delivery.md) ; l'orchestration M3 dans [`workflow-orchestrator.md`](../architecture/workflow-orchestrator.md).

Ce document décrit comment l'orchestrateur exécute la machine à états de manière fiable, idempotente et reprenable. Voir [`state-machine.md`](state-machine.md) pour les états et transitions et [`ADR-0003`](../adr/0003-postgresql-outbox.md).

## 1. Modèle de persistance logique

Chaque module propriétaire possède son schéma PostgreSQL ; les tables ci-dessous sont un modèle logique, pas un schéma physique M0.

### `workflow` (propriétaire : Workflow)

| Table logique | Clé / contenu | Notes |
|---|---|---|
| `workflow_runs` | `id` PK, `repo`, `issue_number`, `state`, `version` (optimistic lock), `risk_level`, `policy_version`, `budget_*`, `iteration_counts` (JSONB), `suspended_from`, `terminal_reason`, `correlation_id`, `created_at`, `updated_at` | Une ligne par workflow. Contrainte d'unicité partielle sur `(repo, issue_number)` pour les workflows actifs selon politique de concurrence. |
| `workflow_events` | `id` PK, `workflow_run_id`, `seq` (unique par run), `event_type`, `schema_version`, `payload` (JSONB), `occurred_at`, `correlation_id`, `causation_id` | Log append-only des faits métier ; permet la reconstitution et l'audit. |
| `workflow_commands` | `idempotency_key` unique, `workflow_run_id`, `command_type`, `payload_hash`, `status`, `result_payload`, `received_at`, `completed_at` | Table d'idempotence des commandes. |
| `outbox_events` | `id`, `aggregate_id`, `event_type`, `payload`, `occurred_at`, `published_at`, `attempts` | Écrit dans la transaction de la transition ; publié par le dispatcher. |
| `step_leases` | `workflow_run_id` PK, `step_name`, `lease_owner`, `lease_expires_at`, `attempt` | Bail d'exécution d'une étape : au plus un worker actif par workflow. |
| `processed_events` | `consumer`, `event_id`, `processed_at` (PK composite) | Déduplication côté consommateur. |

### Autres modules (propriétés)

| Module | Tables logiques principales |
|---|---|
| `specification` | `artifacts`, `artifact_versions` (numéro, hash unique, contenu stocké en objet), `artifact_links`, `validation_results` |
| `agent_execution` | `agent_invocations`, `tool_calls`, `invocation_attempts` |
| `human_approval` | `approval_requests`, `approval_decisions` (unique par demande), `approval_revocations` |
| `code_repository` | `repository_workspaces`, `pull_request_records` (unique actif par `(run, repo)`) |
| `quality_review` | `evidence_bundles`, `test_runs`, `review_reports`, `review_findings`, `quality_gate_evaluations` |
| `governance` | `policies` (versionnées, immuables), `policy_decisions`, `audit_log` (append-only chaîné) |
| `observability` | registre de prompts versionnés (ou dépôt), `evaluation_runs`, `evaluation_results` (pas de données métier critiques) |

## 2. Transaction et outbox

Chaque transition s'exécute dans **une seule transaction PostgreSQL** :

1. Charger le `WorkflowRun` et vérifier la version (`SELECT ... FOR UPDATE` ou mise à jour conditionnelle sur `version`).
2. Évaluer les gardes (politique, compteurs, budget).
3. Appliquer la transition dans l'agrégat (validation des invariants).
4. Écrire `workflow_runs` (état, version+1), `workflow_events` (nouvel événement), `outbox_events` (événement à publier).
5. Éventuellement mettre à jour `step_leases` (libération/réclamation).
6. COMMIT. Un échec annule tout : aucun événement orphelin, aucun état partiel.

Le **dispatcher d'outbox** (in-process ou worker) lit les lignes non publiées en lots (`FOR UPDATE SKIP LOCKED`), les publie aux consommateurs internes et marque `published_at`. Livraison **au moins une fois** : un crash entre l'envoi et le marquage provoque une redélivrance, absorbée par `processed_events` et par l'idempotence des handlers.

**Pas d'event sourcing complet** : l'état courant est la source de vérité opérationnelle ; `workflow_events` fournit l'historique, l'audit et le diagnostic.

## 3. Planification et exécution des étapes

- Une étape planifiée crée un besoin d'exécution (ligne d'outbox / d'état actif). Un worker réclame l'étape via `step_leases` (`FOR UPDATE SKIP LOCKED`, bail TTL + heartbeat).
- Un bail expiré est réclamable : le worker reprend l'étape depuis l'état durable, pas depuis une mémoire locale.
- **Un seul bail actif par workflow** : la sérialisation par workflow évite les transitions concurrentes ; plusieurs workflows progressent en parallèle.
- L'exécution d'un agent passe par l'`AgentInvoker` ; la réponse est un résultat normalisé (succès structuré, `NEEDS_CLARIFICATION`, ou erreur classifiée).
- Avant tout effet externe, l'état « intention » est durable (état courant + étape) ; l'effet lui-même doit être idempotent ou réconciliable.

## 4. Idempotence

| Opération | Clé d'idempotence | Mécanisme |
|---|---|---|
| Commande externe (créer, annuler, approuver) | `Idempotency-Key` fourni par l'appelant | Contrainte unique sur `workflow_commands` ; doublon → retour du résultat enregistré |
| Transition de workflow | `(workflow_run_id, seq/event_id)` + version | Mise à jour conditionnelle de version ; événement unique par transition |
| Événement interne | `event_id` | `processed_events` par consommateur |
| Invocation d'agent | `(workflow_run_id, step_name, attempt)` | Une invocation terminée pour cette clé retourne son résultat persisté |
| Publication d'artefact | `(artifact_id, content_hash)` | Contrainte unique ; contenu identique → version existante réutilisée |
| Décision d'approbation | `approval_id` + statut | Une seule décision finale (`UPDATE ... WHERE status='PENDING'`) |
| Création branche/commit | Workspace + branche déterministe + hash de commit | Vérifier l'existence avant création ; nom de branche déterministe (`specflow/<run-id>`) |
| Création de PR | `(workflow_run_id, repository)` | `PullRequestRecord` unique ; avant création, rechercher une PR existante pour la branche ; renvoi de la PR existante |
| Preuve de tests | `(workflow_run_id, commit_sha, execution_id)` | Enregistrement immuable ; résultat retourné si déjà exécuté |

## 5. Gestion des erreurs

### Classification

| Catégorie | Exemples | Politique |
|---|---|---|
| **Transitoire** | Timeout réseau, 429/5xx GitHub ou LLM, indisponibilité temporaire, bail expiré | Nouvelle tentative avec backoff exponentiel + jitter, nombre borné (ex. 3–5), dans la limite du budget |
| **Permanente** | Validation de schéma impossible après tentatives, 401/403 après rafraîchissement, 404 dépôt, erreur de domaine, refus de politique | Pas de nouvelle tentative ; transition vers `FAILED` ou `ESCALATED` selon la règle |
| **Correctionnelle** | Test en échec, constat de revue bloquant | Boucle de correction bornée (`IMPLEMENTING → TESTING/REVIEWING`) ; escalade au-delà du max |
| **Décision humaine** | Expiration/révocation d'approbation, budget épuisé, ambiguïté | Suspension (`ESCALATED` / `AWAITING_CLARIFICATION`) |

### Backoff et tentatives
- Délai de base configuré par adaptateur, plafond, jitter ; tentative numérotée enregistrée (`StepAttempt`, `InvocationAttempt`).
- Un message définitivement en échec n'est jamais supprimé silencieusement : il est enregistré avec diagnostic et conduit à `FAILED` ou `ESCALATED`.
- Les erreurs sont normalisées en un type commun (`TransientError`, `PermanentError`, `PolicyDenied`, `SchemaViolation`, `Refusal`) avant d'atteindre l'orchestrateur ; le domaine ne connaît ni les codes GitHub ni les codes fournisseurs LLM.

### Effets partiels
- **Création de PR** : si l'appel échoue sans réponse claire, la reprise recherche la PR par branche avant de recréer ; au plus une PR par `(run, repo)`.
- **Commit/branche** : opérations réconciliées avec l'état distant ; un commit déjà présent est réutilisé.
- **Bac à sable** : toujours éphémère ; un crash l'abandonne et le nettoyage est rejoué.
- **Espace de travail** : un nettoyage planifié (événement) est idempotent ; un workspace orphelin est purgé par la politique de rétention.

## 6. Suspension et reprise après validation humaine

1. **Entrée en suspension** : la transition vers `AWAITING_*` persiste l'état, libère tout bail, crée une `ApprovalRequest` (hash d'artefact, règle, échéance) et émet `WorkflowSuspended`. Aucun processus n'est maintenu en vie.
2. **Décision** : la commande humaine (`approve` / `reject` avec motif) est authentifiée, autorisée (rôle + séparation des rôles), idempotente ; elle ne modifie jamais l'état du workflow directement.
3. **Validation** : la décision est enregistrée si la demande est `PENDING`, non expirée, non révoquée, et si le hash de la décision correspond à l'artefact en attente.
4. **Reprise** : l'événement `ApprovalGranted`/`ApprovalRejected` est consommé par l'orchestrateur de façon idempotente ; la transition correspondante est appliquée dans une transaction (consommation unique de l'approbation).
5. **Concurrence** : deux décisions concurrentes sur la même demande → une seule gagne (`WHERE status='PENDING'`), l'autre est rejetée en conflit.
6. **Expiration** : un job ou une vérification à la lecture expire les demandes échues ; une décision tardive est refusée. L'expiration/révocation mène à `ESCALATED` selon la transition T32.
7. **Artefact modifié** : toute nouvelle version invalide l'approbation existante ; une approbation portant sur un hash obsolète est refusée.
8. **Crash pendant la reprise** : la décision est déjà persistée dans `human_approval` et l'événement dans l'outbox ; la reprise rejoue la consommation sans double transition grâce à la déduplication et au numéro de séquence.

## 7. Reprise après crash (walkthrough)

| Crash | État durable | Reprise |
|---|---|---|
| Après commit de la transition vers `IMPLEMENTING`, avant l'invocation du Coding Agent | `IMPLEMENTING`, lease absente/expirée | Le worker réclame l'étape et invoque l'agent |
| Pendant une invocation d'agent | `IMPLEMENTING`, bail expiré | Le bail expire ; la nouvelle tentative utilise la clé `(run, step, attempt)` ; si un résultat a été enregistré, il est réutilisé |
| Après création de la PR GitHub mais avant enregistrement du résultat | `CREATING_PR` | L'adaptateur recherche la PR par branche et la retourne ; transition vers `COMPLETED` |
| Après décision d'approbation mais avant consommation | `AWAITING_*` + décision `APPROVED` | L'événement en outbox est redélivré ; l'orchestrateur consomme l'approbation une seule fois |
| Dispatcher d'outbox arrêté après commit | Événement en outbox non publié | Le dispatcher reprend les lignes `published_at IS NULL` |

## 8. Annulation et compensation

- `CancelRequested` est enregistrée comme commande idempotente. Si un effet externe est en cours (invocation, création de PR), l'annulation est appliquée au **point sûr** suivant : aucune nouvelle étape n'est planifiée ; si la PR vient d'être créée, le workflow se termine normalement (`COMPLETED`) et la PR est signalée à l'humain pour clôture éventuelle — SpecFlow ne ferme pas automatiquement.
- Les espaces de travail et bacs à sable sont nettoyés ; les branches déjà poussées sont laissées à la revue humaine ou supprimées selon la politique de rétention du dépôt (décision ouverte).
- Les effets produits sont listés dans l'événement `WorkflowCancelled` pour compensation/audit.

## 9. Budgets et escalade

- Avant/après chaque invocation, le `BudgetGuard` met à jour la consommation et compare aux plafonds.
- Dépassement → pas d'invocation suivante ; transition vers `ESCALATED` (ou échec selon politique), émission d'une alerte.
- Le nombre maximal d'itérations de correction et de tentatives par étape est une configuration de politique versionnée, visible dans chaque `PolicyDecision`.

## 10. Concurrence et cohérence

- **Par workflow** : sérialisée par bail + verrou optimiste ; pas de transition simultanée.
- **Entre workflows** : parallélisme par workers via `SKIP LOCKED` ; aucune ressource mutable partagée hors base.
- **Entre modules** : cohérence à terme via outbox/événements ; les opérations critiques (publier un artefact, décider une approbation) sont idempotentes et liées par hash.
- Une opération multi-modules (ex. décision d'approbation → reprise) n'utilise pas de transaction distribuée : la décision est source de vérité dans son module et la reprise est un processus idempotent déclenché par événement.

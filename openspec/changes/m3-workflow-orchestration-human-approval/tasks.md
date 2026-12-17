# Tasks — M3 : Workflow Orchestration & Human Approval

> Tâches prévues après validation du cadrage M3. Aucune n'est exécutée pendant ce cadrage. Livraison recommandée en deux incréments (M3.1 puis M3.2), dans un seul changement OpenSpec.

## 1. Socle Event Delivery (M3.1)

- [x] 1.1 Créer le module `event_delivery` (domaine de support, ports, adapters) et la migration Alembic du schéma `eventing` (`inbox_messages`, `dead_letters`, `relay_attempts`, `subscriptions`) avec contraintes uniques et index ; vérifier `upgrade`/`downgrade`/`upgrade` sur PostgreSQL vierge
- [x] 1.2 Implémenter l'enveloppe `EventEnvelope.v1` et les adaptateurs `OutboxSourcePort` M1/M2 (lecture de `outbox_events` uniquement, normalisation payloads/corrélation/clé d'idempotence, sans modification des payloads) ; vérifier par tests que M1 et M2 sont correctement normalisés et que `sdd_events` n'est jamais livré
- [x] 1.3 Implémenter le relais d'outbox transactionnel : claim par `FOR UPDATE SKIP LOCKED`, insertion idempotente des inbox par consommateur abonné, `mark_published` atomique, publication sans consommateur ; vérifier absence de perte et doublons ignorés
- [x] 1.4 Implémenter `InboxPort` (claim avec lease/fencing `lease_epoch` monotone, heartbeat, `mark_processed` conditionnel en dernière instruction, `reschedule`, `dead_letter`, `replay`) et le repo PostgreSQL ; vérifier par test de concurrence/lease expiré qu'un worker au fencing obsolète ne peut pas confirmer ses effets métier
- [x] 1.5 Implémenter la classification d'erreurs, le backoff exponentiel avec jitter, le nombre maximal de tentatives et le passage en Dead Letter Queue ; vérifier retries, DLQ et rejeu opérateur idempotent/audité
- [x] 1.6 Implémenter le recovery au démarrage/périodique (outbox non publiée, leases expirés, messages en attente) et les requêtes/worker de réconciliation ; vérifier les scénarios de crash/reprise 1 à 10
- [x] 1.7 Émettre logs structurés, traces OpenTelemetry techniques (`event.relay`, `event.inbox.claim`, `event.consume`, `workflow.transition`, `workflow.step.execute`, séparées de l'observabilité IA/Langfuse) et métriques (lag outbox, pending, retries, DLQ, leases expirés, maintenance) ; vérifier l'expurgation et les alertes de seuil

## 2. Workflow Orchestrator — domaine et machine à états (M3.1)

- [x] 2.1 Implémenter les value objects (`WorkflowRunId`, `StepName`, `WorkflowState`, `StepState`, `LeaseOwner`, `CycleNumber`, `WorkflowRequestRef`, etc.) et les invariants de base ; vérifier bornes et valeur par défaut
- [x] 2.2 Implémenter l'agrégat `WorkflowRun`, les entités `WorkflowStep`/`StepAttempt` et la table de transitions M0 avec gardes (état, artefact/approbation requis, compteurs, limites) ; vérifier chaque transition autorisée et chaque refus
- [x] 2.3 Implémenter l'idempotence de consommation de `WorkflowRequested.v1` (création `RECEIVED`, liaison scope SDD via port, clés uniques) et la contrainte partielle « un seul workflow actif par Issue » ; vérifier livraison dupliquée et création concurrente
- [x] 2.4 Implémenter les réactions aux événements M2 (`ArtifactValidated`, `ArtifactApproved`, `ArtifactSuperseded`, `ArtifactBecameStale`, `ApprovalBindingInvalidated`) avec `scope_id` explicite utilisé directement (0 appel `GetArtifact`) ou résolution `artifact_id → scope_id` via port de lecture SDD et cache immuable `artifact_scope_index`, escalade sur obsolescence/invalidation ; vérifier 1 seule requête par artefact, événements hors scope ignorés et transitions uniques
- [x] 2.5 Implémenter les réactions aux événements Human Approval (`WORKFLOW_GATE` granted/rejected/expired/revoked ; `ARTIFACT` rejected/expired/revoked) et les gardes de suspension `AWAITING_*`/escalade ; vérifier l'idempotence et l'absence de double transition avec `ArtifactApproved`
- [x] 2.6 Implémenter la planification des étapes, les tentatives et le port `StepExecutorPort` (aucun agent/LLM en M3) ; vérifier qu'un exécuteur absent laisse l'étape en attente sans faux succès
- [x] 2.7 Implémenter les leases d'étapes avec `lease_epoch` monotone, heartbeat, timeouts, retries bornés et reprises après redémarrage ; vérifier expiration de lease, timeout, worker concurrent et échec de confirmation d'un worker expiré (rollback complet)
- [x] 2.8 Implémenter les commandes `CancelWorkflow`, `RerunWorkflow` et reprise/abandon d'escalade (idempotence, version attendue, autorisation humaine mainteneur/opérateur uniquement, aucun SYSTEM/AGENT, nouveau cycle lié) ; vérifier doublons, conflits, refus agent/système et absence de workflow actif

## 3. Workflow Orchestrator — persistance, outbox et observabilité (M3.1)

- [x] 3.1 Créer la migration Alembic du schéma `workflow` (`workflow_runs`, `workflow_steps`, `step_attempts`, `workflow_transitions`, `workflow_commands`, `outbox_events`, `artifact_scope_index`, index/contraintes partielles) ; vérifier migrations sur base vierge
- [x] 3.2 Implémenter les repositories, l'`UnitOfWork` transactionnelle et le verrouillage par workflow (ligne/optimiste, ordre `WorkflowRun` puis `WorkflowStep`) ; vérifier atomicité état + étape + inbox + outbox + audit (`workflow_transitions`/`workflow_commands`) et rollback complet
- [x] 3.3 Implémenter l'outbox workflow et les événements versionnés émis en M3.1 (`WorkflowStarted`, `StepScheduled`, `StepAttemptRecorded`, `WorkflowSuspended`, `WorkflowResumed`, `WorkflowEscalated`, `WorkflowFailed`, `WorkflowCancelled` ; `WorkflowCompleted` réservé M4, aucun chemin `CREATING_PR → COMPLETED` simulé en M3.1) ; vérifier sérialisation, schémas et absence d'événement sur rollback ; livraison outbox workflow reportée au jalon disposant d'un consommateur
- [x] 3.4 Implémenter les actions de réconciliation/alertes spécifiques workflow (workflow actif bloqué, durée maximale, étapes sans progression) ; vérifier détection et escalade selon politique
- [x] 3.5 Écrire les tests de scénarios de panne 1–10 pour Event Delivery et Orchestrator (crash avant/dans/après traitement, lease expiré, concurrence, DLQ, redémarrage, défaillance PostgreSQL) via Testcontainers
- [x] 3.6 Écrire les tests d'architecture/import-linter pour `event_delivery` et `workflow` (domaine pur, application sans adapters, pas d'import croisé de domaines, pas de LLM) et vérifier que **M3.1 n'importe ni ne dépend du module `human_approval`** ; vérifier les contrats

> **Suivi de revue M3.1** : matrice d’atteignabilité documentée dans `docs/architecture/workflow-orchestrator.md` §4 (`RECEIVED` transitoire, `ANALYZING`→`IMPLEMENTING` + `AWAITING_SPEC_APPROVAL`/`AWAITING_PLAN_APPROVAL`/`ESCALATED`/`FAILED`/`CANCELLED` ; `AWAITING_CLARIFICATION`, `TESTING`, `REVIEWING`, `AWAITING_PR_APPROVAL`, `CREATING_PR`, `COMPLETED` réservés M4). Le relais applique backoff/max_attempts/DLQ, le rejeu est audité (refus inclus) et lié à `(dead_letter_id, actor_id)`, la maintenance est déclenchée au démarrage et périodiquement par le runtime, et `create_scope` M2 reste une frontière transactionnelle idempotente non distribuée.

## 4. Human Approval — domaine, politiques et identité (M3.2)

- [ ] 4.1 Implémenter les value objects et agrégats (`ApprovalRequest`, `ApprovalTarget` `ARTIFACT`/`WORKFLOW_GATE`, `ApprovalDecision`, historique) et le cycle de vie `PENDING → APPROVED|REJECTED|EXPIRED|REVOKED` ; vérifier toutes les transitions et refus
- [ ] 4.2 Implémenter les ports `IdentityProviderPort` et `ApprovalPolicyEvaluator` avec adaptateurs de configuration/test (OIDC et seuils réels restant à trancher) et les règles d'autorisation/`four-eyes`/fail-closed ; vérifier refus d'un rôle insuffisant et d'un agent
- [ ] 4.3 Implémenter les commandes `CreateApprovalRequest`, `RecordDecision`, `ExpireDueApprovals`, `RevokeApproval` avec idempotence et concurrence conditionnelle ; vérifier demandes/decisions dupliquées et concurrentes
- [ ] 4.4 Implémenter l'expiration automatique (demandes en attente et approbations à échéance dépassée) et la révocation motivée ; vérifier événements uniques et refus de décision tardive
- [ ] 4.5 Créer la migration Alembic du schéma `approval` (`approval_requests`, `approval_decisions`, `approval_history`, `commands`, `outbox_events`) et les repositories/UoW ; vérifier migrations et transactions atomiques
- [ ] 4.6 Implémenter les événements versionnés `ApprovalRequested`, `ApprovalGranted`, `ApprovalRejected`, `ApprovalExpired`, `ApprovalRevoked` et l'audit append-only ; vérifier absence de secret, corrélation et intégrité
- [ ] 4.7 Implémenter les requêtes de consultation/exploitation (statut, pending, échéances) et les métriques/alertes d'attente et d'expiration ; vérifier les cas de SLA dépassé

## 5. Intégration SDD Engine ↔ Workflow ↔ Human Approval (M3.2)

- [ ] 5.0 (**Prérequis explicite M3.2 — ADR-0024 acceptée**) Implémenter dans M2 la commande additive `ExpireApprovalBinding` (acteur `SYSTEM`, liaison `VALID → EXPIRED`, événement `ApprovalBindingInvalidated` statut `EXPIRED`, idempotence, cible exacte, distinction `EXPIRED`/`REVOKED`) sans modifier les commandes/schémas/payloads existants ; vérifier par les critères d'acceptation ADR-0024 et les tests de non-régression M2 (suite M2 existante verte, `RevokeApproval` toujours `REVOKED`, commandes existantes inchangées) + pont SDD
- [ ] 5.2 Implémenter le pont événementiel `Approval*` → commandes M2 (`ApplyApprovalDecision`, `RevokeApproval`, `ExpireApprovalBinding` pour expiration post-approbation ; aucun appel M2 pour expiration avant décision), résolution/cache de `artifact_version_id` via `GetArtifact`, gestion des échecs via retry/DLQ ; vérifier idempotence, sémantique `EXPIRED` non `REVOKED`, absence de boucle, et dépendance explicite à ADR-0024 livrée
- [ ] 5.1 Implémenter l'adaptateur `ApprovalGateway` côté infrastructure (création idempotente de demande `ARTIFACT`, lecture de décision, aucune dépendance de domaine) sans modifier le contrat M2 ; vérifier requêtes/rejeu et mapping décision
- [ ] 5.3 Brancher les consommateurs/souscriptions (`workflow` sur M1/M2/approval gates, pont SDD sur approval ARTIFACT) et la corrélation `scope_id ↔ workflow_run_id` ; vérifier qu'aucun événement n'est livré deux fois avec effet double
- [ ] 5.4 Écrire les tests d'intégration de bout en bout avec adaptateurs/stubs déterministes : `WorkflowRequested` → workflow → scope → approbation artificielle (stub) → transition ; puis scénarios Human Approval réels avec fake identity/policy ; vérifier la séparation des statuts artefact/demande/workflow
- [ ] 5.5 Écrire les tests de compatibilité des événements, de versionnement de schéma, de bout en bout via inbox/outbox et de reprise après crash sur les schémas combinés M1/M2/M3

## 6. Documentation, sécurité et contrôles finaux

- [x] 6.1 Écrire les tests de sécurité (injection dans payloads d'événements/artefacts sans contrôle du workflow, secrets absents des logs/outbox, acteurs non autorisés pour approbation/annulation/rejeu/relance) ; vérifier refus et audit
- [x] 6.2 Mettre à jour la documentation si des écarts apparaissent (`event-delivery.md`, `workflow-orchestrator.md`, `human-approval.md`, ADR, open-questions, roadmap) et vérifier les liens
- [x] 6.3 Exécuter `uv run pytest -q`, `uv run ruff check src tests migrations`, `uv run mypy src`, `uv run lint-imports`, les migrations Alembic sur base PostgreSQL vierge et `openspec validate m3-workflow-orchestration-human-approval --strict` ; consigner les résultats
- [ ] 6.4 (OQ-06 — décision préalable à la production, aucune durée fixée en M3) Documenter les informations nécessaires à l'arbitrage des durées et préparer la politique de rétention/archivage par table (outbox, inbox, DLQ, workflow, approval, audit) ; **ne fixer aucune durée arbitraire et interdire toute purge automatique tant que la politique n'est pas validée** ; vérifier qu'aucun job de purge n'est activé par défaut et que les invariants de non-purge (`published_at IS NULL`, `PENDING`, `PROCESSING`) sont testés

## Workflow follow-up

- Revue humaine du cadrage M3 et arbitrage des OQ-04, OQ-05, OQ-06, OQ-15, OQ-21 à OQ-24.
- Après implémentation et revue des incréments M3.1/M3.2 : archiver le changement et vérifier la mise à jour des specs `event-delivery`, `workflow-orchestration`, `human-approval`.

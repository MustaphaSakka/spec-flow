# Tasks — MVP agentique (MVP-0 à MVP-5)

> Seul MVP-0 est réalisé dans ce changement de cadrage documentaire. MVP-1 à MVP-5 sont planifiés et restent non démarrés jusqu'à validation explicite.

## 1. MVP-0 — Cadrage documentaire

- [x] 1.1 Créer l'ADR-0025 « MVP Agentic Pipeline and Deterministic Orchestration » formalisant les 8 agents, la séparation agents/orchestrateur, l'orchestration séquentielle déterministe, le résultat structuré, les validations humaines, la progression MVP et le refus des complexités prématurées ; vérifier sa présence, son statut et son entrée dans `docs/adr/README.md`
- [x] 1.2 Créer le changement OpenSpec `mvp-agentic-pipeline` (`proposal.md`, `design.md`, specs delta `mvp-pipeline`, `agent-execution`, `specification-management`, `tasks.md`) avec exigences testables et incréments MVP-0 à MVP-5 ; vérifier `uv run openspec validate mvp-agentic-pipeline --strict`
- [x] 1.3 Remplacer la « suite non cadrée » de `docs/roadmap.md` par les incréments MVP-0 à MVP-5 avec objectif, périmètre, critères d'acceptation et dépendances ; vérifier la cohérence des statuts et des références
- [x] 1.4 Compléter `CLAUDE.md` pour rappeler la priorité MVP, les 8 agents initiaux, le rôle central de l'orchestrateur, l'interdiction de complexifier prématurément et le rapport concis obligatoire, sans dupliquer la documentation d'architecture ; vérifier la concision et les liens
- [x] 1.5 Vérifier la cohérence entre ADR-0025, `docs/architecture/agents.md`, specs OpenSpec existantes, OpenSpec `mvp-agentic-pipeline` et roadmap ; vérifier les liens Markdown et confirmer par `git diff --name-only` qu'aucun fichier de code ou migration n'a été modifié
- [x] 1.6 Conserver explicitement les questions ouvertes non arbitrées (fournisseur/modèle LLM MVP-3, workspace/sandbox de production, identité OIDC/GitHub OAuth, budgets tokens/coûts/durées, rétention OQ-06) dans le design, l'ADR et/ou la roadmap ; vérifier qu'aucune décision non validée n'est inventée

## 2. MVP-1 — Orchestration avec agents simulés

- [x] 2.1 Étendre le contrat d'étape de `workflow` (`StepExecutionResult` structuré : statuts normalisés, artefacts/références produits, erreurs classifiées) et vérifier par tests unitaires les statuts et refus ; dépend de MVP-0 validé
- [x] 2.2 Implémenter les transitions aval déterministes `IMPLEMENTING → TESTING → REVIEWING → AWAITING_PR_APPROVAL/CREATING_PR → COMPLETED/FAILED` avec compteur d'itérations configurable (3 par défaut) et `ESCALATED` à l'épuisement, dans la transaction de fencing de l'étape ; vérifier par tests domaine, unitaires et PostgreSQL/Testcontainers (idempotence, reprise, rollback, concurrence)
- [x] 2.3 Ajouter le profil M2 `mvp` v1 additif et la vérification de chaîne complète avant PR, sans modifier `minimal`/`standard` ; vérifier les tests de non-régression M2 et les validations intermédiaires séquentielles
- [x] 2.4 Créer le squelette `agent_execution` (contrats `AgentContext`/`AgentResult` des 8 agents, validateur de schéma, runtime simulé déterministe, idempotence d'invocation `(workflow_run_id, step_name, attempt)`, frontières/imports) ; vérifier par tests d'architecture et tests unitaires des contrats et refus d'outils/agents hors roster
- [x] 2.5 Brancher l'orchestrateur sur les agents simulés, les adaptateurs fake repository/quality/approval et l'ouverture des portes SPEC/PLAN/PR avec approbations simulées ; vérifier par test E2E déterministe `WorkflowRequested → COMPLETED` sans LLM, GitHub sortant ni sandbox réelle, y compris rejets, boucles bornées, annulation et reprise
- [x] 2.6 Adapter le bootstrap/composition root au mode simulé et documenter le mode CI déterministe ; vérifier qu'aucun appel externe ni secret n'est requis

Preuves MVP-1 : tests unitaires `tests/unit/agent_execution/`, `tests/unit/specification/test_mvp_profile.py`, `tests/unit/workflow/test_mvp_configuration.py` ; tests d'architecture `tests/architecture/test_mvp_1_boundaries.py` ; tests PostgreSQL/Testcontainers `tests/integration/test_postgres_mvp_1.py` (E2E `WorkflowRequested → COMPLETED`, portes et rejets simulés, corrections/escalade, idempotence, leases/reprise, annulation, non-parallélisme, refus `AGENT`/`SYSTEM`) ; non-régression M1/M2/M3.1 vérifiée. Documentation : `docs/architecture/agents.md` §6, `docs/architecture/workflow-orchestrator.md` §12, `docs/architecture/open-questions.md` inchangé (aucun budget tokens/coût arbitré).

## 3. MVP-2 — Approbations humaines persistées (sous-ensemble minimal livré)

- [x] 3.1 Créer le bounded context `human_approval` (domaine, application, adaptateurs, bootstrap) et le schéma PostgreSQL `approval` via migration réversible `0005_mvp_2_human_approval` : `approval_requests`, `approval_decisions` (unique par demande, immuable par trigger), `approval_history` append-only, `approval_commands` idempotentes, `outbox_events` ; statuts `PENDING/APPROVED/REJECTED` ; contraintes d'intégrité et verrouillage concurrent ; vérifier par tests domaine, unitaires et PostgreSQL/Testcontainers
- [x] 3.2 Implémenter l'identité locale configurée (`LocalIdentityProvider` JSON : `operator_id`, rôles, permissions), l'autorisation fail-closed (`maintainer`/`operator` + `approval.read`/`approval.decide` par porte), le refus de `simulated-approver`, des agents et de `SYSTEM` ; documenter les limites (autorisation locale sans OIDC/OAuth) ; vérifier par tests unitaires et d'intégration
- [x] 3.3 Intégrer les portes SPEC/PLAN/PR au workflow M3.1 sans couplage : port `ApprovalPort` idempotent, création persistée des demandes à l'entrée des états d'attente, outbox `human_approval` relayée par Event Delivery, pont de composition `specification.approval_bridge` appelant M2 `ApplyApprovalDecision` avec acteur `SYSTEM`, reprise/rejet/feedback, contrôle d'artefact obsolète via `ArtifactStatusPort`, reprise après interruption et idempotence des événements/commandes
- [x] 3.4 Brancher les portes SPEC (obligatoire), PLAN (obligatoire) et PR (activée par défaut, configurable) sans porte après PRD ; vérifier E2E déterministe persistant `WorkflowRequested → COMPLETED`, rejets SPEC/PLAN/PR avec corrections, porte PR désactivée, reprise après redémarrage et impossibilité de contournement par `SYSTEM`/agent
- [x] 3.5 Implémenter la CLI opérateur minimale `specflow-approvals` (`pending`, `show`, `artifact`, `approve`, `reject`, `history`, commentaires, clé d'idempotence) utilisant uniquement `HumanApprovalService`, sans accès direct aux tables ni API/UI publique ; vérifier par tests CLI/PostgreSQL
- [ ] 3.6 Implémenter les statuts `EXPIRED`/`REVOKED`, `ExpireDueApprovals`, `RevokeApproval`, la commande additive M2 `ExpireApprovalBinding` (ADR-0024) et le pont d'expiration/révocation — différé hors MVP-2 minimal
- [ ] 3.7 Implémenter `four-eyes`, les politiques/seuils avancés (OQ-05) et l'authentification forte OIDC/OAuth/GitHub OAuth (OQ-04) — différé avant M3.2 complet en production

Preuves MVP-2 : tests unitaires `tests/unit/human_approval/` (domaine, identité locale, parser CLI) ; tests d'architecture `tests/architecture/test_mvp_2_boundaries.py` et contrats `lint-imports` ; tests PostgreSQL/Testcontainers `tests/integration/test_postgres_mvp_2_human_approval.py` (persistance/audit/idempotence, décisions concurrentes, immutabilité par triggers, artefacts obsolètes, rôles/permissions, portes SPEC/PLAN/PR approuvées/rejetées, reprise après redémarrage, CLI) ; migration `upgrade → downgrade base → upgrade` vérifiée. Documentation : `docs/architecture/human-approval.md` §10, `workflow-orchestrator.md` §13, `docs/adr/0026-*.md`, roadmap/README/CLAUDE.md.

## 4. MVP-3 — Agents cognitifs

- [ ] 4.1 Implémenter `LlmGateway` (port + adaptateur fournisseur configurable + mode fake déterministe CI), `PromptRegistry` versionné immuable et schémas de sortie des agents Product/Specification/Architecture/Planning ; vérifier tests unitaires/intégration avec provider fake et absence de dépendance fournisseur dans le domaine
- [ ] 4.2 Implémenter le runtime `agent_execution` complet (composition du contexte borné, exécution des outils autorisés en lecture/M2, validation stricte des sorties avant effet, persistance des invocations/usage tokens/coût, idempotence) ; vérifier sorties invalides rejetées, outils hors politique refusés/audités et reprise sans double effet
- [ ] 4.3 Brancher les quatre agents cognitifs au workflow via les outils M2 (`ProposeArtifactVersion`, validation, références) et le profil `mvp`, en conservant les portes SPEC/PLAN et l'absence de porte PRD ; vérifier E2E déterministe `Issue → Plan approuvé` avec provider fake puis contrat d'adaptateur réel
- [ ] 4.4 Ajouter les spans OTel `agent.invocation`, `llm.chat`, `tool.call` et l'adaptateur Langfuse optionnel derrière abstraction, avec redaction et enregistrement prompt/modèle/tokens/coût ; vérifier absence de secret et continuité du pipeline si Langfuse indisponible
- [ ] 4.5 Documenter les décisions de fournisseur/modèle LLM, budgets et prompts ; vérifier que les questions ouvertes non arbitrées (fournisseur définitif, budgets) sont tranchées avant mise en service

## 5. MVP-4 — Coding et Testing

- [ ] 5.1 Implémenter `code_repository` minimal : workspace Git éphémère isolé par workflow, branche déterministe `specflow/<run-id>`, commit tracé, protections contre branche protégée, migration Alembic réversible ; vérifier par tests d'intégration PostgreSQL et workspace/SQLAlchemy/architecture
- [ ] 5.2 Implémenter `SandboxPort` avec prototype conteneur durci (non-root, réseau désactivé par défaut, limites CPU/mémoire/PID/disque/durée, éphémère, sans secret d'infrastructure) et adaptateur de test déterministe ; vérifier l'isolation et les refus/limites
- [ ] 5.3 Implémenter `quality_review` minimal : exécution de tests sous sandbox liée au hash du commit, persistance des preuves (`TEST`/`EVIDENCE`), porte qualité et traces de traçabilité vers M2 ; vérifier qu'aucune preuve déclarée sans exécution n'est acceptée
- [ ] 5.4 Implémenter les agents Coding et Testing avec outils bornés (`repo.read/write`, `repo.commit`, `sandbox.exec`), boucle de correction bornée (3 itérations par défaut/configurable) et escalade à l'épuisement ; vérifier E2E déterministe/fake de `IMPLEMENTING → TESTING→ REVIEWING` et retours `TESTING → IMPLEMENTING`, ainsi que les tests PostgreSQL de reprise/fencing
- [ ] 5.5 Mettre à jour la documentation d'exploitation (sandbox, workspace, preuves, limites) et vérifier qu'aucune purge automatique n'est activée (OQ-06)

## 6. MVP-5 — Review et PR

- [ ] 6.1 Implémenter le rapport de revue structuré dans `quality_review` (constats localisés, sévérité, conclusion `PASS`/`CHANGES_REQUESTED`) et la porte PR ; vérifier l'indépendance de revue (refus si même agent/exécution que le code) et les boucles bornées
- [ ] 6.2 Implémenter l'agent Review et son branchement au workflow (`REVIEWING` → `AWAITING_PR_APPROVAL`/`CREATING_PR`/`IMPLEMENTING`/`ESCALATED`) ; vérifier par tests déterministes et PostgreSQL les transitions, rejets et reprises
- [ ] 6.3 Implémenter l'adaptateur GitHub App en moindre privilège (`contents: write`, `pull_requests: write`, aucun droit de fusion/fermeture/approbation), la création idempotente de PR, la recherche de PR existante par branche et `PullRequestRecord` ; vérifier les tests d'idempotence/reprise et l'absence d'opération de fusion
- [ ] 6.4 Implémenter l'agent PR, la transition `CREATING_PR → COMPLETED` avec `WorkflowCompleted`, l'audit/outbox et la description SDD complète (artefacts, tests, risques, approbations) ; vérifier E2E `Issue → Pull Request` avec faux GitHub puis dépôt de test sans fusion automatique
- [ ] 6.5 Exécuter les contrôles complets (`pytest`, `ruff`, `mypy`, `lint-imports`, migrations PostgreSQL vierge, `openspec validate mvp-agentic-pipeline --strict`), mettre à jour docs/OpenSpec et vérifier l'absence de régression M1/M2/M3.1

## Workflow follow-up

- Revue humaine du cadrage MVP-0 et validation explicite avant de démarrer MVP-1.
- Après validation de chaque incrément, mettre à jour les tâches réellement démontrées et la roadmap.
- Archiver le changement `mvp-agentic-pipeline` uniquement après achèvement et revue des incréments livrés, avec validation explicite.
- Trancher avant les incréments concernés : fournisseur/modèle LLM (MVP-3), workspace/sandbox de production (MVP-4), identité réelle OIDC/GitHub OAuth (MVP-2/3), budgets tokens/coûts/durées, rétention OQ-06.

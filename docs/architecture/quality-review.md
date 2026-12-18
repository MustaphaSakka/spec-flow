# Quality & Review (MVP-4) — Sandbox et preuves

Bounded context `quality_review` (`src/specflow/quality_review/`, schéma PostgreSQL `quality_review`). Voir ADR-0007 et ADR-0028.

## SandboxPort et politique
- `SandboxPort.execute(SandboxExecutionRequest) -> SandboxExecutionResult` : aucune chaîne shell ; commande définie par politique versionnée (`TestCommandDefinition` : `command_id`, `program`, `args`, rôles autorisés `testing`/`coding`, timeout, working directory relative, marqueurs de succès/erreur d'environnement, variables non secrètes explicitement autorisées). Les noms de variables ressemblant à des secrets sont refusés.
- `DockerSandboxAdapter` (prototype durci) : conteneur éphémère `--rm`, `--network none` par défaut (configurable), rootfs `--read-only`, `--user 65534:65534`, `--cap-drop ALL`, `--security-opt no-new-privileges`, `--pids-limit`, `--memory`/`--memory-swap`, `--cpus`, tmpfs `/tmp` borné, unique bind du workspace en lecture seule (politique Testing interdit l'écriture workspace), aucun socket Docker, `docker rm -f` en nettoyage. Image explicitement configurée.
- `DeterministicSandboxAdapter` : double de test CI sans processus hôte/Docker ; résultats explicitement scriptés ; utilisé par le mode CI déterministe (aucune prétention de sécurité sandbox réelle).
- Limites assumées : isolation Docker standard (pas gVisor/microVM) ; quota disque du bind read-only non appliqué par le noyau ; pinning par digest à imposer en production ; OQ-01 non tranchée.

## Exécution et preuves
- `QualityReviewService.run_test_command(workflow_run_id, workspace_id, command_id, idempotency_key, role)` : vérifie la politique et le rôle, exige un workspace cible propre ( sinon `BLOCKED`/`WORKSPACE_NOT_CLEAN`), résout le `commit_sha` exact, exécute dans la sandbox, classe `PASS/FAIL/BLOCKED/ERROR` :
  - `ERROR` : erreur sandbox/infrastructure ;
  - `BLOCKED` : timeout, limite de ressources, workspace non propre, erreur d'environnement configurée, commande absente (126/127), **code sortie 0 sans marqueur de succès** ;
  - `FAIL` : code de sortie non nul hors erreurs d'environnement ;
  - `PASS` : code 0 avec marqueur de succès requis.
- Persistance `test_runs` (commande, statut, exit, durée, compteurs `passed/failed/skipped/total` lorsque disponibles, extraits expurgés/tronqués, hashes, `idempotency_key` unique, `result_payload`) et `evidence_bundles` (bundle JSON déterministe + `bundle_hash`), liés au `commit_sha` et au workflow.
- Références M2 produites par le Testing Agent : `TEST` (`test-run:<id>`) et `EVIDENCE` (`evidence:<id>`) avec le hash de contenu et le SHA du commit. Aucun type M2 ajouté.
- Idempotence : même clé → même résultat sans nouvelle exécution/preuve ; preuves immuables ; aucune purge automatique.

## Observabilité
- Spans OTel techniques : `sandbox.execute` (commande, image, workspace, exit, durée, statut, timeout/limite, code d'erreur), `testing.run` (workflow/workspace/commit/commande/rôle, statut sandbox/exit), `testing.result` (outcome, compteurs, hash de preuve). Logs structurés sans secret ni sortie brute ; extraits de preuve expurgés/limités.

## Tests
- `tests/unit/quality_review/test_sandbox_policy_and_docker.py` (exécuté, sans Docker réel) : politique, refus secrets/rôles, drapeaux de durcissement Docker, erreurs/timeouts, sandbox déterministe.
- `tests/integration/test_postgres_mvp_4_execution.py` (exécuté sans Docker) : classification, idempotence, preuves PostgreSQL, workspace non propre.
- Test Docker réel opt-in `test_mvp4_docker_sandbox_opt_in_real_execution` dans le même module : **skippé par défaut** (`SPECFLOW_SANDBOX_DOCKER_TESTS=1`, `SPECFLOW_SANDBOX_TEST_IMAGE`) et non exécuté dans cette phase.


## 12. MVP-5 — rapports de revue persistants

- Table `review_reports` (même migration `0008_mvp_5_review_pr_github`) : `workflow_run_id`, `workflow_step_id`, `attempt`, `status APPROVED/CHANGES_REQUESTED/BLOCKED/ERROR`, `summary`, `reviewed_commit_sha`, `findings` JSONB, `evidence_refs` JSONB, `proposal`/`proposal_hash` (proposition PR préparée après revue approuvée), `invocation` JSONB, unique `(workflow_run_id, workflow_step_id, attempt)`.
- L'agent Review réel (`review@v1`) vérifie le SHA revu, l'absence de finding pour `APPROVED` et la présence d'une preuve `TEST` `PASS` sur exactement le commit courant ; l'agent PR (`pull_request@v1`) prépare la proposition en lecture seule avec références strictement issues du contexte. Les rapports sont enregistrés via `QualityReviewService.record_review_report` (idempotent) et relus par l'étape `create_pr`.
- Limites : preuves de tests MVP-4 liées au commit et à la sandbox ; la revue n'exécute aucun outil et ne modifie jamais le code ou les tests ; aucune purge automatique (OQ-06).

# Code Repository (MVP-4)

Bounded context `code_repository` (`src/specflow/code_repository/`, schéma PostgreSQL `code_repository`, migration réversible `0007_mvp_4_code_quality`). Voir ADR-0028.

## Responsabilités
- Registre des dépôts autorisés (`registered_repositories`) : `repository_id`, `full_name`, `clone_source`, `default_branch`, `active`. Seul un dépôt enregistré et actif peut être cloné ; toute URL/chemin issu d'une issue est refusé.
- Workspace isolé par `workflow_run_id` (`repository_workspaces`) : chemin `<workspace_root>/<workflow_run_id>` (UUID, sans traversal), branche déterministe `specflow/<workflow-run-id>` créée depuis la branche de base vérifiée, commit de base et HEAD tracés.
- Commits (`workspace_commits`) : SHA, parent, branche, message, `task_keys`, rôle agent, fichiers modifiés, `change_hash` SHA-256, clé d'idempotence unique par workspace.
- Outils agents bornés : liste/lecture/recherche/écriture/création de fichiers dans le workspace, commit, pas d'accès `.git`, pas de symlinks/traversées/chemins absolus, limites de taille configurables (`WorkspaceLimits`).
- Nettoyage explicite idempotent : `CREATING → READY → ACTIVE → COMPLETED / FAILED → CLEANUP_PENDING → CLEANED`; suppression du dossier uniquement sur demande, les lignes de traçabilité restent (aucune purge automatique OQ-06).

## Git et sécurité
- `CliGitBackend` exécute `git` avec des arguments structurés (`shell=False`), hooks désactivés (`core.hooksPath` vide), config globale vierge, `GIT_TERMINAL_PROMPT=0`, identité de commit fixe (`SpecFlow <specflow@local>`), branche protégée interdite comme branche de travail, collision de branche refusée.
- Credential HTTPS éphémère fourni par `GitCredentialProviderPort` (`SPECFLOW_GIT_TOKEN`/`GIT_TOKEN`, `SPECFLOW_GIT_USERNAME`) via en-tête de configuration Git en environnement ; jamais dans URL, commande, logs, traces ou artefacts.
- Reprise : workspace `CREATING` repris avec la même ligne/ref après nettoyage du dossier partiel ; commit adopté après crash post-git si HEAD avance sans enregistrement DB ; commit idempotent par clé ; nettoyage reprenable après crash.
- `WorkspaceExecutionInfo` expose au bootstrap/sandbox le chemin hôte et l'état propre (jamais aux LLM) ; l'adaptateur de composition `WorkspaceStepAdapter` implémente `WorkspaceStepPort` pour le workflow.

## Limites
- Git local/host du worker exécuté avec les binaires installés ; pas de clone externe dans la phase actuelle.
- Le prototype ne crée ni n'approuve de Pull Request ; Review/PR restent simulés.

## Tests
- `tests/integration/test_postgres_mvp_4_execution.py` : cycle de vie, idempotence, isolation, commits, sécurité de chemins, nettoyage sur dépôt Git synthétique local (exécuté) ; E2E pipeline déterministe avec workspace réel et sandbox déterministe (exécuté).

## 10. MVP-5 — branche contrôlée et livraison GitHub

- Le workspace reste la seule source des commits ; `get_workspace_diff` expose un diff Git borné/expurgé pour la revue et `get_execution_info` vérifie la propreté (head enregistré et aucun changement non committé) avant toute livraison. Une modification du workspace après approbation invalide l'approbation (`PR_APPROVAL_STALE`).
- La branche `specflow/<workflow-run-id>` est poussée sans force via `github_integration.CliGitBranchPublisher` uniquement après vérification de l'approbation liée à la proposition et de l'allowlist ; la branche de base enregistrée est vérifiée côté GitHub. Aucun push vers `main`/`master`/branche protégée, aucune réécriture d'historique, aucun jeton persisté dans le workspace ou PostgreSQL. La PR distante est persistée dans `github_integration.pull_requests` (clé d'idempotence et clé naturelle uniques).

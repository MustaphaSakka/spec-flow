# Spec Delta — Code Repository et Workspace (MVP-4)

## ADDED Requirements

### Requirement: Registre de dépôts autorisés et clone contrôlé

Le contexte `code_repository` SHALL enregistrer les dépôts autorisés et refuser tout clone d'un dépôt non enregistré/inactif ou toute URL/chemin dérivé d'une issue.

#### Scenario: Dépôt enregistré uniquement
- **WHEN** un workspace est demandé pour un `repository_id`
- **THEN** le dépôt doit être présent et actif dans `registered_repositories`, sinon l'opération est refusée.

#### Scenario: Source de clone sûre
- **WHEN** un dépôt est enregistré avec une URL ou un chemin
- **THEN** seuls une URL `https://` sans credentials/query ou un chemin local absolu sans traversée sont acceptés ; Git est appelé avec des arguments listés, sans shell, hooks désactivés et prompt désactivé.

#### Scenario: Credential éphémère
- **WHEN** un clone HTTPS nécessite un jeton
- **THEN** le jeton provient de l'environnement via un port de credentials et n'apparaît jamais dans l'URL, la ligne de commande, les logs, les traces ou les artefacts.

### Requirement: Workspace isolé et branche déterministe par workflow

Chaque `workflow_run_id` SHALL disposer d'au plus un workspace PostgreSQL et d'un répertoire dédié, sur une branche `specflow/<workflow-run-id>` créée depuis une branche de base vérifiée, sans modifier la branche principale ni utiliser de branche protégée.

#### Scenario: Création et idempotence
- **WHEN** le workspace est demandé une ou plusieurs fois pour un workflow
- **THEN** une seule ligne et un seul répertoire existent, la branche est créée depuis le SHA de base vérifié, et un rejeu retourne le workspace existant sans recréation.

#### Scenario: Isolation et collision
- **WHEN** deux workflows utilisent le même dépôt
- **THEN** ils disposent de répertoires et de branches distincts ; une branche déjà existante ou protégée est refusée ; l'écriture sur la branche principale est impossible.

#### Scenario: Reprise après interruption
- **WHEN** une création ou un commit est interrompu
- **THEN** une nouvelle tentative reprend la ligne `CREATING` ou adopte le HEAD Git déjà commité sans double commit ni double effet.

### Requirement: Commits tracés et idempotents

Le commit d'un workspace SHALL être créé uniquement en état `ACTIVE`, lier SHA, parent, branche, message, tâches, rôle agent, fichiers modifiés et hash de changement, et être idempotent par clé.

#### Scenario: Commit de travail
- **WHEN** des modifications existent dans le workspace actif et qu'un commit est demandé
- **THEN** les modifications sont commitées sur la branche du workflow, enregistrées dans `workspace_commits` et le HEAD du workspace est mis à jour.

#### Scenario: Rejeu de commit
- **WHEN** le même commit est rejoué avec la même clé d'idempotence
- **THEN** le commit existant est retourné sans nouveau commit ; un workspace sans changement et sans commit échoue explicitement.

### Requirement: Outils bornés et cycle de vie du workspace

Les opérations d'agent SHALL passer par des outils applicatifs limités au répertoire du workspace, avec refus des accès hors workspace, `.git`, symlinks, traversées et tailles excessives ; le cycle de vie MUST être `CREATING → READY → ACTIVE → COMPLETED / FAILED → CLEANUP_PENDING → CLEANED`.

#### Scenario: Accès interdit
- **WHEN** un agent tente `.git`, `../`, un chemin absolu, une URL ou un symlink hors workspace
- **THEN** l'opération est refusée sans effet de bord.

#### Scenario: Nettoyage explicite
- **WHEN** le nettoyage d'un workspace est demandé
- **THEN** le dossier est supprimé de façon idempotente sous la racine autorisée et le statut passe à `CLEANED` en conservant les lignes/historique ; aucune purge automatique n'est déclenchée.

### Requirement: Observation du workspace et des dépôts

Les opérations SHALL émettre les spans OpenTelemetry techniques `workspace.create`, `workspace.cleanup`, `repository.clone`, `repository.branch.create`, `repository.commit` avec identifiants workflow/workspace/commit, sans secret ni contenu de fichier.

#### Scenario: Trace workspace
- **WHEN** un workspace est créé, cloné, branché, commité ou nettoyé
- **THEN** le span correspondant porte les identifiants workflow/workspace/commit et l'issue, sans chemin hôte sensible ni contenu de fichier.

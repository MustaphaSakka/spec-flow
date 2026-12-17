# Spec Delta — Workflow Orchestration (M3)

## ADDED Requirements

### Requirement: Consommation idempotente de WorkflowRequested.v1
L'orchestrateur SHALL consommer `WorkflowRequested.v1` via l'inbox du service de livraison d'événements, créer un `WorkflowRun` à l'état `RECEIVED` et lier un `SpecificationScope` via un port applicatif du SDD Engine ; la consommation MUST être idempotente par identifiant d'événement et clé d'idempotence.

#### Scenario: Création d'un workflow
- **WHEN** un événement `WorkflowRequested.v1` valide est reçu pour une Issue éligible
- **THEN** un `WorkflowRun` `RECEIVED` est créé, un scope de spécification est créé ou retrouvé via le port SDD, et l'identifiant du scope est persisté avec le workflow

#### Scenario: Redélivrance de l'événement
- **WHEN** le même `WorkflowRequested.v1` est redélivré après un commit réussi
- **THEN** l'inbox et les clés uniques empêchent la création d'un second workflow et l'événement est marqué traité sans nouvel effet

#### Scenario: Payload invalide
- **WHEN** un `WorkflowRequested.v1` ne respecte pas son schéma
- **THEN** l'événement est isolé en Dead Letter Queue par la couche de livraison et aucun `WorkflowRun` n'est créé

### Requirement: Un seul workflow actif par Issue
L'orchestrateur SHALL garantir par contrainte PostgreSQL partielle qu'au plus un `WorkflowRun` est actif pour un couple `(repositoryId, issueNumber)` ; une tentative de création concurrente ou répétée MUST ne pas créer un second workflow actif ni échouer en erreur serveur non maîtrisée.

#### Scenario: Deux demandes concurrentes pour la même Issue
- **WHEN** deux événements déclenchent la création d'un workflow pour la même Issue au même instant
- **THEN** un seul `WorkflowRun` actif est créé et l'autre traitement aboutit en doublon idempotent sans erreur non gérée

#### Scenario: Cycle précédent terminé
- **WHEN** un workflow est dans un état terminal pour cette Issue
- **THEN** la contrainte partielle n'interdit plus la création d'un nouveau cycle par une commande de relance autorisée

### Requirement: Machine à états déterministe et préconditions
L'orchestrateur SHALL appliquer uniquement les états et transitions déclarés dans la machine à états M0, avec des gardes explicites (état courant, événement, artefact ou approbation requis, compteurs, budget) ; ni un agent ni un LLM MUST pouvoir modifier l'état ou contourner une garde.

#### Scenario: Événement inattendu dans l'état courant
- **WHEN** un événement arrive pour un workflow dans un état où il n'est pas attendu
- **THEN** aucune transition n'est appliquée, l'événement est marqué traité et le rejet est audité selon la politique

#### Scenario: Garde non satisfaite
- **WHEN** une transition exige un artefact approuvé et frais et que l'artefact n'est pas dans cet état
- **THEN** la transition est refusée et l'état du workflow reste inchangé

#### Scenario: Tentative de modification par un agent
- **WHEN** un agent ou un contenu suggère un état ou une transition
- **THEN** l'instruction est ignorée : seul l'orchestrateur mute l'état sur commande ou événement validé

### Requirement: Transitions pilotées par les événements SDD et d'approbation
L'orchestrateur SHALL réagir aux événements de cycle de vie des artefacts (`ArtifactValidated`, `ArtifactApproved`, `ArtifactSuperseded`, `ArtifactBecameStale`, `ApprovalBindingInvalidated`) et aux événements de `Human Approval` destinés aux gates de workflow, en corrélant l'événement au bon `WorkflowRun` via le scope ou l'identifiant de workflow.

#### Scenario: Artefact approuvé
- **WHEN** l'artefact attendu dans un état `AWAITING_*` devient approuvé et frais pour le scope du workflow
- **THEN** l'orchestrateur applique la transition autorisée correspondante une seule fois et journalise la cause

#### Scenario: Dépendance devenue obsolète ou approbation invalidée
- **WHEN** un événement `ArtifactBecameStale` ou `ApprovalBindingInvalidated` concerne un artefact requis par un workflow actif
- **THEN** le workflow ne poursuit pas automatiquement et passe à `ESCALATED` avec un motif normalisé, sauf transition explicitement définie par la politique

#### Scenario: Événement d'un autre workflow
- **WHEN** un événement d'artefact ou d'approbation appartient à un autre scope ou workflow
- **THEN** il est ignoré par ce workflow sans modification d'état

### Requirement: Étapes, tentatives et exécution déléguée
Chaque étape de workflow SHALL être persistée avec un état explicite (`PENDING`, `LEASED`, `SUCCEEDED`, `FAILED`, `CANCELLED`), un numéro de tentative et une clé d'idempotence `(workflowRunId, stepName, attempt)` ; l'exécution d'une étape SHALL être déléguée à un port `StepExecutor`, sans appel LLM ni exécution d'agent dans M3.

#### Scenario: Étape planifiée
- **WHEN** une transition active une étape
- **THEN** une ligne d'étape `PENDING` avec tentative 1 et clé d'idempotence est créée atomiquement avec la transition

#### Scenario: Exécuteur indisponible
- **WHEN** aucun adaptateur `StepExecutor` n'est disponible pour une étape
- **THEN** l'étape reste en attente sans être marquée réussie ni échouée artificiellement et le workflow ne progresse pas sur cette étape

#### Scenario: Relance d'une tentative
- **WHEN** une étape échoue de façon transitoire et est retentée
- **THEN** une nouvelle tentative avec un numéro distinct et la même étape est enregistrée sans écraser l'historique des tentatives

### Requirement: Leases, heartbeat et timeouts des étapes
Le worker d'exécution SHALL réclamer une étape avec un lease identifié par un jeton de fencing monotone (`leaseEpoch`), un propriétaire et une échéance, renouveler le lease pendant l'exécution et libérer ou expirer le lease en cas de timeout ; la confirmation d'un résultat MUST vérifier le fencing et au plus un worker MUST détenir un lease actif.

#### Scenario: Expiration de lease
- **WHEN** un worker s'arrête pendant l'exécution et son lease expire
- **THEN** l'étape redevient réclamable et une nouvelle tentative est planifiée selon la politique de retry

#### Scenario: Timeout d'étape
- **WHEN** une étape dépasse la durée maximale autorisée
- **THEN** l'exécution est interrompue, le lease est libéré ou invalidé et l'échec est traité selon la politique de retry ou d'escalade

#### Scenario: Worker concurrent
- **WHEN** deux workers tentent de réclamer la même étape
- **THEN** un seul lease est accordé et l'autre worker ne l'exécute pas

#### Scenario: Résultat d'un worker expiré
- **WHEN** un worker dont le lease a été repris avec un `leaseEpoch` supérieur tente de confirmer le résultat de son étape
- **THEN** la confirmation échoue au contrôle de fencing, la transaction est annulée et le résultat n'est pas enregistré

### Requirement: Gestion des erreurs et reprise des étapes
L'orchestrateur SHALL classifier les échecs d'étape en transitoires ou permanents, appliquer un nombre maximal de tentatives avec backoff et jitter aux erreurs transitoires, et diriger les erreurs permanentes ou tentatives épuisées vers `FAILED` ou `ESCALATED` selon la politique.

#### Scenario: Erreur transitoire d'étape
- **WHEN** une étape échoue avec une erreur classée transitoire et que le nombre maximal de tentatives n'est pas atteint
- **THEN** une nouvelle tentative est planifiée avec backoff et jitter

#### Scenario: Échec permanent
- **WHEN** une étape échoue avec une erreur permanente
- **THEN** aucune nouvelle tentative automatique n'est planifiée et le workflow passe à `FAILED` ou `ESCALATED` avec un motif explicite

#### Scenario: Reprise après redémarrage
- **WHEN** le service redémarre alors qu'une étape est `LEASED` avec un lease expiré
- **THEN** l'étape est reprise ou retentée depuis l'état durable sans dupliquer la transition ou l'étape

### Requirement: Suspension et reprise après validation humaine
L'orchestrateur SHALL persister les états `AWAITING_*` sans aucun lease actif et ne les reprendre que sur preuve valide (artefact approuvé et frais ou décision de gate conforme) ; un rejet MUST diriger le workflow vers l'état de révision prévu, une expiration ou révocation vers `ESCALATED`.

#### Scenario: Entrée en suspension
- **WHEN** une transition atteint une porte d'approbation requise
- **THEN** l'état `AWAITING_*` est persisté, aucun lease n'est détenu et le workflow ne consomme plus de ressource d'exécution jusqu'à la reprise

#### Scenario: Rejet d'approbation
- **WHEN** une décision `REJECTED` est reçue pour la porte en attente
- **THEN** l'orchestrateur applique la transition de révision prévue avec le motif et ne planifie pas l'étape suivante

#### Scenario: Approbation invalidée
- **WHEN** l'approbation associée à une porte en attente expire ou est révoquée
- **THEN** le workflow passe à `ESCALATED` avec un motif normalisé et reste visible pour l'exploitation

### Requirement: Concurrence et cohérence transactionnelle
Toute mutation d'un `WorkflowRun` SHALL s'exécuter dans une transaction PostgreSQL sérialisée par workflow (verrou de ligne ou version optimiste) incluant l'état, les étapes, l'inbox, l'outbox et l'audit ; les transitions concurrentes MUST être sérialisées sans perte de mise à jour.

#### Scenario: Commande concurrente et événement
- **WHEN** une commande d'annulation et un événement d'artefact ciblent le même workflow simultanément
- **THEN** les traitements sont sérialisés, une seule transition cohérente est appliquée et le second traitement observe le nouvel état

#### Scenario: Échec transactionnel
- **WHEN** l'écriture d'un événement d'outbox échoue après la mise à jour de l'état
- **THEN** la transaction complète est annulée, l'état et l'inbox restent inchangés et aucun événement n'est publié

### Requirement: Relance contrôlée après échec, annulation ou terminaison
L'orchestrateur SHALL permettre à un humain autorisé (mainteneur ou opérateur) de relancer un workflow terminal via une commande explicite `RerunWorkflow`, créant un nouveau cycle lié au workflow précédent avec une nouvelle clé d'idempotence, sans modifier l'historique du cycle terminé.

#### Scenario: Relance d'un workflow échoué
- **WHEN** un mainteneur relance un workflow `FAILED` sans autre workflow actif pour la même Issue
- **THEN** un nouveau `WorkflowRun` avec `cycle = cycle + 1` et un lien vers le précédent est créé à l'état `RECEIVED`

#### Scenario: Relance pendant un workflow actif
- **WHEN** une relance est demandée alors qu'un workflow actif existe pour la même Issue
- **THEN** la commande est refusée avec un conflit explicite sans créer de nouveau cycle

#### Scenario: Relance par un agent
- **WHEN** un agent tente de relancer un workflow
- **THEN** la commande est refusée et auditée

### Requirement: Commandes d'orchestration idempotentes et annulation
Les commandes d'orchestration (`CancelWorkflow`, `RerunWorkflow`, reprise/abandon d'escalade) SHALL être idempotentes par clé, vérifier la version attendue et n'autoriser l'annulation qu'à un point sûr ; une annulation MUST ne planifier aucune nouvelle étape ni création de PR et enregistrer les ressources à nettoyer.

#### Scenario: Commande dupliquée
- **WHEN** la même commande d'annulation est rejouée avec la même clé d'idempotence
- **THEN** une seule transition d'annulation est appliquée et le résultat existant est retourné

#### Scenario: Conflit de version
- **WHEN** une commande cible une version attendue du workflow qui n'est plus la version courante
- **THEN** la commande est refusée avec un conflit explicite sans modifier l'état

#### Scenario: Annulation pendant une étape
- **WHEN** une annulation est demandée pendant qu'une étape est en cours d'exécution
- **THEN** l'étape est interrompue ou son résultat ignoré au point sûr et le workflow passe à `CANCELLED` sans planifier la suite

### Requirement: Événements de workflow et outbox
L'orchestrateur SHALL écrire dans son outbox les événements versionnés de son cycle de vie (`WorkflowStarted`, `StepScheduled`, `StepAttemptRecorded`, `WorkflowSuspended`, `WorkflowResumed`, `WorkflowEscalated`, `WorkflowCompleted`, `WorkflowFailed`, `WorkflowCancelled`) dans la transaction de la transition correspondante.

#### Scenario: Événement de transition
- **WHEN** un workflow passe de `RECEIVED` à `ANALYZING`
- **THEN** un événement `WorkflowStarted` versionné référençant le workflow, le scope et la corrélation est écrit dans l'outbox du module workflow

#### Scenario: Aucun événement en cas de rollback
- **WHEN** la transaction de transition échoue
- **THEN** aucun événement de workflow n'est conservé dans l'outbox

### Requirement: Limites d'exécution et escalade
L'orchestrateur SHALL faire respecter des limites configurables de nombre d'étapes, tentatives, itérations et durée ; lorsqu'une limite est atteinte, le workflow MUST s'arrêter sans poursuivre automatiquement et passer à `ESCALATED` ou `FAILED` selon la politique, avec un motif explicite.

#### Scenario: Limite de tentatives atteinte
- **WHEN** une étape dépasse le nombre maximal de tentatives configuré
- **THEN** l'orchestrateur applique la transition d'échec ou d'escalade prévue et n'en planifie pas de nouvelle

#### Scenario: Durée maximale dépassée
- **WHEN** un workflow actif dépasse sa durée maximale configurée
- **THEN** il est escaladé ou échoue selon la politique et une alerte est émise

### Requirement: Résolution et cache de corrélation des événements M2
L'orchestrateur SHALL corréler un événement M2 dépourvu de `scope_id` en résolvant `artifact_id → scope_id` via un port de lecture publié du SDD Engine, puis `scope_id → WorkflowRun` ; le mapping `artifact_id → scope_id` étant immuable, il MUST être mis en cache localement afin de limiter la résolution à une requête par artefact.

#### Scenario: Événement M2 avec scope explicite
- **WHEN** un événement M2 contient déjà `scope_id` (ex. `ArtifactVersionCreated`, `ExternalReferenceLinked`)
- **THEN** l'orchestrateur l'utilise directement sans appel de résolution

#### Scenario: Résolution unique par artefact
- **WHEN** plusieurs événements M2 concernent le même `artifact_id` sans `scope_id`
- **THEN** le port de lecture SDD n'est appelé qu'une fois pour cet artefact et les événements suivants utilisent le cache local immuable

#### Scenario: Résolution impossible
- **WHEN** le port de lecture SDD est temporairement indisponible ou ne trouve pas l'artefact
- **THEN** l'événement est retenté ou isolé en Dead Letter Queue selon la classification, sans transition de workflow inventée

### Requirement: Audit et observabilité de l'orchestration
L'orchestrateur SHALL tracer chaque transition, commande, tentative d'étape, reprise et décision d'escalade via des logs structurés, des traces OpenTelemetry et un audit append-only corrélé par `workflowRunId`, sans journaliser de secret.

#### Scenario: Trace d'une transition
- **WHEN** une transition de workflow est appliquée
- **THEN** un span et un événement d'audit contiennent le workflow, l'état source, l'état cible, la cause et la corrélation

#### Scenario: Alerte sur workflows bloqués
- **WHEN** un workflow actif ne progresse plus au-delà du seuil configuré
- **THEN** une métrique et une alerte de réconciliation signalent le workflow concerné

### Requirement: Frontières de l'orchestrateur
L'orchestrateur SHALL rester propriétaire de l'état et des transitions du workflow et MUST déléguer la spécification, les approbations, le code, les tests et les PR à leurs contextes respectifs via des ports ou événements, sans accès direct à leurs tables ni dépendance à un fournisseur LLM.

#### Scenario: Création du scope de spécification
- **WHEN** l'orchestrateur a besoin d'un scope SDD pour un nouveau workflow
- **THEN** il invoque le contrat applicatif publié du SDD Engine et ne lit ni ne modifie directement le schéma `specification`

#### Scenario: Aucun pilotage par LLM
- **WHEN** une étape fait intervenir un futur agent
- **THEN** l'agent ne reçoit qu'un contrat d'exécution et ne peut pas modifier l'état du workflow ; seule la réponse normalisée via le port d'exécution peut être prise en compte par l'orchestrateur

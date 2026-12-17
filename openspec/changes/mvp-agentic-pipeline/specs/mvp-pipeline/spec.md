# Spec Delta — MVP Agentic Pipeline

## ADDED Requirements

### Requirement: Périmètre borné et exécution strictement séquentielle
Le MVP SHALL exécuter le parcours `GitHub Issue → PRD → Spécification → Architecture → Plan → Code → Tests → Review → Pull Request` avec exactement les 8 agents spécialisés définis dans `docs/architecture/agents.md`, orchestrés séquentiellement par le module `workflow` M3.1 ; aucun autre agent, aucun parallélisme intra-workflow, aucune délégation entre agents et aucune communication directe entre agents MUST être introduits.

#### Scenario: Un seul agent actif par workflow
- **WHEN** un `WorkflowRun` progresse dans le MVP
- **THEN** au plus une étape est active à la fois et un seul agent est invoqué pour cette étape ; aucun autre agent n'est lancé en parallèle pour ce workflow

#### Scenario: Tentative de communication directe ou de délégation
- **WHEN** un agent tente d'invoquer un autre agent ou de lire un état non fourni dans son `AgentContext`
- **THEN** le runtime refuse l'opération, journalise la tentative et aucun effet métier n'est produit

#### Scenario: Tentative de mutation de l'état du workflow
- **WHEN** un agent ou un contenu externe tente de modifier l'état, la transition ou une garde du workflow
- **THEN** la tentative est ignorée ou refusée et auditée ; seul l'orchestrateur applique les transitions

#### Scenario: Agent hors roster MVP
- **WHEN** une configuration ou un résultat référence un agent qui n'appartient pas aux 8 agents du MVP
- **THEN** l'invocation est refusée et aucune étape ni transition n'est créée

### Requirement: Flux séquentiel et déclencheurs de transition
L'orchestrateur SHALL appliquer les transitions du pipeline MVP avec un déclencheur unique et déterministe par transition : événements M2 pour les artefacts `analyze`/`specify`/`architect`/`plan`, résultats d'étape structurés pour `implement`/`test`/`review`/`create_pr`, commandes humaines pour les portes et décisions d'escalade.

#### Scenario: Progression issue du PRD vers la spécification
- **WHEN** l'étape `analyze` a produit un `PRD` valide dans le scope et que l'événement M2 `ArtifactValidated` est consommé
- **THEN** le workflow passe de `ANALYZING` à `SPECIFYING` et planifie l'étape `specify`

#### Scenario: Porte SPEC obligatoire
- **WHEN** la `FUNCTIONAL_SPECIFICATION` est validée par M2 dans `SPECIFYING`
- **THEN** le workflow entre en `AWAITING_SPEC_APPROVAL`, sans aucune étape active, et attend une décision humaine liée au hash exact

#### Scenario: Architecture et spécification technique complètes
- **WHEN** l'étape `architect` est en cours dans `ARCHITECTING`
- **THEN** le workflow ne passe à `PLANNING` qu'après validation M2 des deux artefacts `ARCHITECTURE_DOCUMENT` et `TECHNICAL_SPECIFICATION` du scope

#### Scenario: Porte PLAN obligatoire
- **WHEN** l'`IMPLEMENTATION_PLAN` et ses `TASK` associées sont validés dans `PLANNING`
- **THEN** le workflow entre en `AWAITING_PLAN_APPROVAL`, sans étape active, et attend une décision humaine liée au hash exact

#### Scenario: Production du changement de code
- **WHEN** l'agent Coding retourne un résultat structuré `SUCCEEDED` avec une référence `CODE_CHANGE` (branche et commit) valide
- **THEN** l'orchestrateur applique la transition `IMPLEMENTING → TESTING` dans la transaction finale de fencing de l'étape et planifie l'étape `test`

#### Scenario: Tests réussis
- **WHEN** l'agent Testing retourne un résultat structuré `SUCCEEDED` avec une preuve de tests exécutés liée au commit candidat
- **THEN** l'orchestrateur applique la transition `TESTING → REVIEWING` et planifie l'étape `review`

#### Scenario: Tests en échec correctible
- **WHEN** l'agent Testing retourne un échec correctible et que le compteur d'itérations est inférieur au maximum configuré
- **THEN** l'orchestrateur incrémente le compteur et applique `TESTING → IMPLEMENTING` avec le feedback structuré dans le contexte de l'étape suivante

#### Scenario: Revue conforme
- **WHEN** l'agent Review retourne `PASS` et que la porte PR est activée
- **THEN** l'orchestrateur passe en `AWAITING_PR_APPROVAL` ; si la porte PR est désactivée par configuration, il passe directement à `CREATING_PR`

#### Scenario: Revue demandant des modifications
- **WHEN** l'agent Review retourne `CHANGES_REQUESTED` et que le compteur d'itérations est inférieur au maximum configuré
- **THEN** l'orchestrateur incrémente le compteur et revient à `IMPLEMENTING` avec les constats structurés

#### Scenario: Création de Pull Request terminée
- **WHEN** l'agent PR retourne `SUCCEEDED` avec un `PullRequestRecord` idempotent confirmé
- **THEN** l'orchestrateur applique la transition `CREATING_PR → COMPLETED` et émet l'événement versionné `WorkflowCompleted`

### Requirement: Validations humaines du MVP
Le système SHALL appliquer les portes humaines du MVP : `SPEC` obligatoire, `PLAN` obligatoire, `PR` activée par défaut et configurable ; aucune porte humaine supplémentaire ne MUST être exigée après le PRD, la validation M2 du PRD étant suffisante. Seuls des humains autorisés peuvent décider ; les agents et les acteurs `SYSTEM` ne peuvent jamais prendre une décision humaine.

#### Scenario: Validation M2 du PRD suffisante
- **WHEN** le `PRD` est validé par M2 sans demande d'approbation humaine
- **THEN** le workflow peut progresser vers `SPECIFYING` sans porte humaine supplémentaire

#### Scenario: Décision SPEC ou PLAN approuvée
- **WHEN** un humain autorisé approuve la demande liée au hash exact de l'artefact `FUNCTIONAL_SPECIFICATION` ou `IMPLEMENTATION_PLAN`
- **THEN** l'artefact est approuvé via le chemin M2 et le workflow reprend vers `ARCHITECTING` ou `IMPLEMENTING` selon la porte

#### Scenario: Rejet d'une porte
- **WHEN** un humain autorisé rejette la porte SPEC, PLAN ou PR avec un motif
- **THEN** le workflow revient à l'état de révision prévu (`SPECIFYING`, `PLANNING` ou `IMPLEMENTING` selon le scope du rejet) sans planifier d'étape non autorisée

#### Scenario: Expiration ou révocation d'approbation
- **WHEN** une approbation requise expire ou est révoquée avant la reprise
- **THEN** le workflow passe à `ESCALATED` avec un motif normalisé et aucune poursuite silencieuse

#### Scenario: Acteur non humain
- **WHEN** un agent ou un acteur `SYSTEM` tente de prendre une décision sur une porte humaine
- **THEN** la décision est refusée et auditée

#### Scenario: Mode MVP-1 avec approbations simulées
- **WHEN** le pipeline est exécuté en mode MVP-1 de test avec un adaptateur d'approbation simulé déterministe
- **THEN** les portes peuvent être franchies uniquement par le port simulé, sans persistance ni interface humaine réelle, et ce mode est identifiable comme non-production

#### Scenario: Mode MVP-2 avec approbations persistées
- **WHEN** le pipeline est exécuté en mode MVP-2
- **THEN** chaque demande, décision, refus, expiration ou révocation est persistée, auditée et tracée par événements, et l'opérateur humain autorisé peut décider via une CLI minimale sans API/UI publique

### Requirement: Limites d'itération, reprise et fiabilité
Le système SHALL borner les boucles de correction à un maximum configurable de 3 itérations par défaut, escalader à l'épuisement, réutiliser les mécanismes de leases/fencing/retries/outbox/DLQ/recovery de M3.1 et ne MUST effectuer aucune purge automatique tant que la politique OQ-06 n'est pas arbitrée.

#### Scenario: Épuisement des itérations
- **WHEN** `TESTING` ou `REVIEWING` échoue une nouvelle fois alors que le compteur d'itérations a atteint le maximum configuré
- **THEN** l'orchestrateur arrête les itérations automatiques et passe le workflow à `ESCALATED` avec le motif normalisé correspondant

#### Scenario: Reprise après crash pendant une étape
- **WHEN** un worker s'arrête pendant l'exécution d'une étape d'agent et que son lease expire
- **THEN** une nouvelle tentative reprend l'étape depuis l'état durable avec la clé d'idempotence `(workflow_run_id, step_name, attempt)` sans double effet ni double transition

#### Scenario: Épuisement du budget
- **WHEN** un budget configuré (tokens, coût ou durée) est épuisé
- **THEN** aucune invocation suivante n'est lancée et le workflow passe à `ESCALATED`

#### Scenario: Aucune purge automatique
- **WHEN** le pipeline MVP fonctionne en l'absence de politique de rétention arbitrée
- **THEN** aucune purge automatique de l'outbox, de l'inbox, des DLQ, des workflows, des invocations ou des audits n'est activée

#### Scenario: Relance ou annulation
- **WHEN** un humain autorisé annule ou relance un workflow
- **THEN** les commandes M3.1 existantes s'appliquent de manière idempotente et aucune nouvelle étape n'est planifiée pour un workflow annulé

### Requirement: Intégrations, exécution progressive et sécurité du MVP
Le MVP SHALL exécuter les agents selon des modes progressifs : agents simulés déterministes (MVP-1 et CI), `LlmGateway` derrière un port configurable (MVP-3, mode fake en CI), workspace Git et sandbox (MVP-4), GitHub App (MVP-5) ; aucun mode ne MUST permettre la fusion automatique.

#### Scenario: Mode CI déterministe
- **WHEN** le pipeline est exécuté en intégration continue
- **THEN** les agents et le fournisseur LLM utilisent un mode fake/simulé déterministe sans appel réseau externe ni secret réel

#### Scenario: Appel LLM derrière port
- **WHEN** un agent cognitif réel est invoqué en MVP-3
- **THEN** l'appel passe par `LlmGateway` avec fournisseur/modèle configurés, prompt versionné et sortie structurée validée avant tout effet de bord

#### Scenario: Sandbox d'exécution
- **WHEN** du code ou des tests sont exécutés en MVP-4
- **THEN** l'exécution se déroule dans un environnement éphémère isolé, non-root, sans secret d'infrastructure et avec réseau sortant désactivé par défaut selon le prototype retenu

#### Scenario: Permissions GitHub App
- **WHEN** le PR Agent ou le workspace utilise l'API GitHub
- **THEN** l'intégration utilise une GitHub App limitée à `contents: write` et `pull_requests: write`, sans permission ni opération de fusion, de fermeture ou d'approbation de Pull Request

#### Scenario: Idempotence de création de PR
- **WHEN** une création de PR est rejouée après timeout ou crash
- **THEN** l'adaptateur recherche la PR existante pour la branche `specflow/<run-id>` et retourne son enregistrement sans créer de doublon

#### Scenario: Fusion toujours humaine
- **WHEN** un composant ou un agent demande une fusion de Pull Request
- **THEN** l'opération est impossible et refusée ; la fusion reste une action humaine sur GitHub

#### Scenario: Interface opérateur minimale
- **WHEN** un opérateur humain interagit avec le pipeline en MVP-2
- **THEN** il utilise une CLI minimale avec identité configurée et rôles explicites ; aucune API ou UI publique n'est requise par le MVP

### Requirement: Observabilité du pipeline MVP
Le système SHALL réutiliser l'observabilité OpenTelemetry technique existante et prévoir les traces d'invocation d'agent, d'appel LLM, d'outil et de sandbox avec corrélation par `workflow_run_id`, `step_name`, `attempt`, `invocation_id` et identifiants d'artefact ; Langfuse MUST rester optionnel derrière une abstraction.

#### Scenario: Trace d'invocation d'agent
- **WHEN** un agent est invoqué pour une étape
- **THEN** un span `agent.invocation` est émis avec agent/version, prompt/version, modèle/fournisseur, hashes d'entrée/sortie, statut et latence, sans secret ni contenu sensible

#### Scenario: Trace d'appel LLM, outil et sandbox
- **WHEN** l'agent effectue un appel LLM ou un outil ou une commande sandbox
- **THEN** des spans `llm.chat`, `tool.call` et `sandbox.command` sont émis avec les attributs définis dans `docs/architecture/observability.md`, et aucun secret n'est journalisé

#### Scenario: Langfuse indisponible
- **WHEN** l'adaptateur Langfuse optionnel est désactivé ou indisponible
- **THEN** le pipeline continue et la télémétrie OpenTelemetry technique n'est pas bloquée

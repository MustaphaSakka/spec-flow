# Spec Delta — GitHub Integration

## Purpose

Recevoir, authentifier, valider et normaliser les webhooks GitHub portant des événements d'Issue, appliquer la politique d'activation par label, persister de façon idempotente et transactionnelle les livraisons et intakes, et préparer la création d'un workflow par un événement `WorkflowRequested` durable.

## ADDED Requirements

### Requirement: Réception des webhooks avec corps brut
Le système SHALL exposer un point d'entrée HTTP de réception des webhooks GitHub qui lit le corps brut intact avant tout parsing, l'utilise pour la vérification cryptographique et répond en moins de 2 secondes hors indisponibilité de la base.

#### Scenario: Webhook valide accepté
- **WHEN** GitHub envoie un `POST` signé de type `issues` avec un payload conforme
- **THEN** le système conserve le corps brut pour la vérification, traite la livraison et retourne `202 Accepted` avec un corps de résultat structuré

#### Scenario: Corps trop volumineux
- **WHEN** le corps de la requête dépasse la limite configurée
- **THEN** la requête est rejetée avec `413 Payload Too Large` sans parsing ni persistance

#### Scenario: Type de contenu non supporté
- **WHEN** la requête n'est pas de type `application/json`
- **THEN** elle est rejetée avec `415 Unsupported Media Type` sans traitement

### Requirement: Vérification de la signature HMAC SHA-256
Le système SHALL vérifier l'en-tête `X-Hub-Signature-256` par HMAC SHA-256 du corps brut avec le secret du webhook, en comparaison à temps constant, avant tout parsing ou effet de bord ; il MUST accepter le secret courant et un secret précédent pendant une rotation.

#### Scenario: Signature valide
- **WHEN** la signature HMAC SHA-256 calculée avec le secret courant correspond à l'en-tête fourni
- **THEN** la livraison poursuit son traitement

#### Scenario: Signature invalide
- **WHEN** la signature fournie ne correspond pas au corps brut
- **THEN** le système refuse la requête avec `401 Unauthorized`, ne parse pas le corps et ne crée aucun enregistrement métier

#### Scenario: Signature absente ou malformée
- **WHEN** l'en-tête `X-Hub-Signature-256` est absent ou ne respecte pas le format `sha256=<hexadécimal>`
- **THEN** le système refuse la requête avec `401 Unauthorized` avant tout parsing

#### Scenario: Rotation de secret
- **WHEN** une livraison est signée avec le secret précédent encore configuré
- **THEN** la signature est acceptée et la livraison est traitée

### Requirement: Validation stricte des en-têtes et du payload
Le système SHALL valider les en-têtes requis (`X-GitHub-Event`, `X-GitHub-Delivery`, `X-Hub-Signature-256`) et les champs du payload `issues` nécessaires via des schémas Pydantic stricts ; toute requête malformée MUST être rejetée avec `400 Bad Request` sans persistance d'intake ni événement.

#### Scenario: Payload malformé
- **WHEN** un payload signé de type `issues` ne contient pas le numéro d'Issue ou le dépôt requis, ou contient un type invalide
- **THEN** le système répond `400 Bad Request` et aucune livraison n'est enregistrée comme traitée

#### Scenario: En-tête de livraison manquant
- **WHEN** l'en-tête `X-GitHub-Delivery` est absent
- **THEN** la requête est rejetée avec `400 Bad Request` sans effet de bord

#### Scenario: Champs inconnus
- **WHEN** le payload contient des champs supplémentaires non utilisés par le modèle d'ingestion
- **THEN** le système les ignore ou les rejette selon le schéma sans modifier le comportement des champs connus

### Requirement: Détection des événements Issues pertinents
Le système SHALL ne considérer comme déclencheurs que les événements `issues` dont l'action appartient à `opened`, `labeled` ou `reopened` ; les autres événements ou actions MUST être journalisés comme ignorés sans créer d'intake.

#### Scenario: Événement non-Issue
- **WHEN** GitHub envoie un événement signé `push`
- **THEN** la livraison est enregistrée avec un résultat ignoré et aucun intake n'est créé

#### Scenario: Action Issue non déclenchante
- **WHEN** une livraison `issues` a pour action `edited` ou `closed`
- **THEN** la livraison est enregistrée comme ignorée et aucun intake n'est créé

### Requirement: Vérification du dépôt et de l'installation
Le système SHALL accepter une Issue uniquement si le dépôt est enregistré et actif, si l'identifiant d'installation correspond à celui configuré pour ce dépôt et si l'identité d'application cible correspond à celle de SpecFlow ; sinon la livraison MUST être refusée sans intake ni événement de sortie.

#### Scenario: Dépôt non autorisé
- **WHEN** un webhook signé provient d'un dépôt absent du registre ou inactif
- **THEN** le système répond `403 Forbidden`, enregistre le refus pour audit et ne crée ni intake ni événement `WorkflowRequested`

#### Scenario: Installation incohérente
- **WHEN** l'identifiant d'installation du payload ne correspond pas à celui configuré pour le dépôt
- **THEN** la livraison est refusée avec `403 Forbidden` sans création d'intake

### Requirement: Activation opt-in par label
L'activation d'un dépôt SHALL fonctionner en mode opt-in : une Issue n'est retenue que si elle est ouverte, si l'action est déclenchante et si elle porte le label d'activation configuré pour le dépôt (label dédié, défaut `specflow`) ; le label absent ou une Issue fermée MUST être ignorés sans intake.

#### Scenario: Issue sans label d'activation
- **WHEN** une Issue est ouverte dans un dépôt enregistré mais ne porte pas le label d'activation
- **THEN** la livraison est enregistrée comme ignorée et aucun intake n'est créé

#### Scenario: Label ajouté à une Issue ouverte
- **WHEN** l'événement `issues` d'action `labeled` concerne le label d'activation sur une Issue ouverte d'un dépôt actif
- **THEN** un intake est créé et un événement `WorkflowRequested` est planifié dans l'outbox

#### Scenario: Issue ouverte avec label déjà présent
- **WHEN** l'événement `issues` d'action `opened` concerne une Issue ouverte portant déjà le label d'activation
- **THEN** un intake est créé et un événement `WorkflowRequested` est planifié

#### Scenario: Issue fermée avec label
- **WHEN** une Issue fermée porte le label d'activation sur un événement déclencheur
- **THEN** la livraison est ignorée et aucun intake n'est créé

### Requirement: Normalisation et contenu non fiable
Le système SHALL normaliser chaque Issue activée en objets métier immuables (`IssueSnapshot`, `IssueIntake`) aux champs bornés ; le titre, le corps, les labels et les métadonnées d'auteur MUST être traités comme des données non fiables, sans interprétation ni exécution.

#### Scenario: Normalisation d'une Issue
- **WHEN** une Issue est activée
- **THEN** l'intake contient les identifiants du dépôt et de l'installation, le numéro d'Issue, le snapshot borné (titre, corps, auteur, labels, état, URL, dates) et la décision d'activation

#### Scenario: Contenu d'Issue hostile
- **WHEN** le titre ou le corps d'une Issue contient des instructions ou du balisage hostiles
- **THEN** ce contenu est conservé comme texte de données dans le snapshot, sans influencer la politique d'activation, les décisions ou les logs

#### Scenario: Champs hors limites
- **WHEN** un champ texte dépasse la taille maximale autorisée par le schéma d'ingestion
- **THEN** la livraison est rejetée avec `400 Bad Request` ou tronquée selon la règle documentée, sans dépasser les bornes du snapshot

### Requirement: Idempotence des livraisons
Le système SHALL identifier chaque livraison par l'en-tête `X-GitHub-Delivery` ; une livraison déjà enregistrée MUST ne pas être retraitée ni produire un second intake ou événement, et la réponse MUST rester un succès idempotent.

#### Scenario: Livraison dupliquée
- **WHEN** la même livraison `X-GitHub-Delivery` est reçue une seconde fois
- **THEN** le système retourne `202 Accepted` avec le résultat déjà enregistré et ne crée ni nouvel intake ni nouvel événement

#### Scenario: Livraisons concurrentes identiques
- **WHEN** deux requêtes simultanées portent le même `X-GitHub-Delivery`
- **THEN** une seule est traitée effectivement et l'autre retourne le résultat existant sans second événement

### Requirement: Unicité par Issue et concurrence
Le système SHALL garantir au plus un `IssueIntake` et un `WorkflowRequested` par couple `(repository_id, issue_number)` ; une seconde livraison déclenchante distincte pour la même Issue MUST être enregistrée comme doublon d'Issue sans nouvel événement.

#### Scenario: Deux événements déclenchants pour la même Issue
- **WHEN** une Issue reçoit successivement un événement `opened` puis un événement `labeled` avec le label d'activation
- **THEN** le premier événement crée l'intake et l'événement `WorkflowRequested`, le second est enregistré comme doublon sans second événement

#### Scenario: Concurrence sur la même Issue
- **WHEN** deux livraisons distinctes déclenchent la même Issue au même instant
- **THEN** une seule crée l'intake et l'événement `WorkflowRequested`, l'autre échoue proprement en doublon sans erreur serveur

### Requirement: Persistance transactionnelle et outbox
Le système SHALL persister dans une même transaction PostgreSQL l'enregistrement de la livraison, la création éventuelle de l'intake et l'écriture de l'événement dans l'outbox ; en cas d'échec, aucune de ces écritures ne MUST être partiellement conservée.

#### Scenario: Succès atomique
- **WHEN** une livraison active valide est traitée
- **THEN** la livraison, l'intake et la ligne d'outbox sont visibles ensemble après commit

#### Scenario: Échec de persistance
- **WHEN** l'écriture de l'outbox échoue après l'insertion de l'intake
- **THEN** la transaction est annulée, ni livraison ni intake ni outbox ne sont conservés et le système retourne `500`

### Requirement: Événement WorkflowRequested versionné
Le système SHALL écrire dans l'outbox un événement `WorkflowRequested` avec un schéma versionné contenant l'identifiant d'événement, la clé d'idempotence, le dépôt, l'installation, le snapshot d'Issue, la décision d'activation et la corrélation ; il MUST ne contenir aucun secret et ne créer aucun `WorkflowRun`.

#### Scenario: Contenu de l'événement
- **WHEN** un intake est créé
- **THEN** la ligne d'outbox contient un événement `WorkflowRequested` de version de schéma `1` avec toutes les références nécessaires au futur orchestrateur

#### Scenario: Aucune création de workflow en M1
- **WHEN** une livraison active est traitée
- **THEN** aucun `WorkflowRun` ni transition de workflow n'est créé ; seul l'événement préparatoire est persisté dans l'outbox

### Requirement: Journalisation structurée expurgée
Le système SHALL émettre des logs structurés corrélés par livraison, dépôt, Issue et trace, et MUST ne jamais journaliser le secret webhook, la signature, le corps brut ou le contenu intégral de l'Issue.

#### Scenario: Rejet pour signature invalide journalisé
- **WHEN** une requête échoue à la vérification de signature
- **THEN** un événement de sécurité est journalisé avec corrélation et motif générique, sans corps, signature ni secret

#### Scenario: Traitement réussi corrélé
- **WHEN** une livraison est traitée
- **THEN** les logs contiennent `delivery_id`, `repository_id`, `issue_number` le cas échéant, le résultat et la durée, sans contenu d'Issue

### Requirement: Gestion des erreurs et codes HTTP
Le système SHALL classifier les erreurs en client (`400`, `401`, `403`, `413`, `415`), succès idempotent (`202`) et erreur serveur transitoire (`500`) ; une erreur interne MUST retourner `500` sans détail sensible et déclencher un rollback, permettant à GitHub de réessayer.

#### Scenario: Erreur interne
- **WHEN** une erreur inattendue survient pendant le traitement
- **THEN** le système retourne `500` avec un corps générique, annule la transaction et journalise l'erreur avec son identifiant de corrélation

#### Scenario: Requête invalide non retentée
- **WHEN** une requête échoue à la validation ou à la politique d'autorisation
- **THEN** le système retourne le code client approprié sans créer d'outbox, et la réponse ne révèle aucun détail interne

### Requirement: Configuration et secrets GitHub App
Le système SHALL charger la configuration GitHub App et les secrets de webhook depuis une source sécurisée (environnement ou gestionnaire de secrets), échouer au démarrage si le secret courant est absent, et ne MUST jamais exposer un secret dans les logs, artefacts, outbox ou réponses.

#### Scenario: Secret absent au démarrage
- **WHEN** le service démarre sans secret de webhook configuré
- **THEN** le démarrage échoue explicitement sans accepter de webhook

#### Scenario: Secret non exposé
- **WHEN** une livraison est traitée ou rejetée
- **THEN** ni la valeur du secret ni la signature calculée n'apparaissent dans les logs, la base ou la réponse

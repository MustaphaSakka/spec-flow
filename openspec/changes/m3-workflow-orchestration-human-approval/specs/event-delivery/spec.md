# Spec Delta — Event Delivery

## Purpose

Fournir une consommation fiable, idempotente et observable des événements produits par les outbox M1, M2 et M3 dans PostgreSQL, avec livraison au moins une fois, inbox par consommateur, leases, retry, Dead Letter Queue, recovery et réconciliation.

## ADDED Requirements

### Requirement: Outbox producteur et transaction de remise
Chaque module producteur SHALL écrire ses événements dans son outbox dans la même transaction que la mutation métier ; le relais MUST, dans une même transaction PostgreSQL, insérer les entrées d'inbox des consommateurs abonnés et marquer l'outbox publiée. Une mutation ou une remise annulée ne MUST laisser aucune écriture partielle.

#### Scenario: Mutation annulée
- **WHEN** une transaction métier échoue après l'écriture d'un événement dans l'outbox
- **THEN** l'événement n'est pas conservé et aucun consommateur ne le reçoit

#### Scenario: Handoff avant publication
- **WHEN** un événement est remis avec succès aux inbox de tous les consommateurs abonnés
- **THEN** sa ligne d'outbox est marquée publiée dans la même transaction de remise et ne reste pas indéfiniment non publiée

#### Scenario: Aucun consommateur abonné
- **WHEN** un événement ne correspond à aucun abonnement actif
- **THEN** le relais le marque publié sans créer d'entrée d'inbox

#### Scenario: Crash pendant la remise
- **WHEN** le relais s'arrête après avoir inséré certaines entrées d'inbox et avant le commit de la transaction de remise
- **THEN** ni les entrées d'inbox ni `published_at` ne sont conservées et la remise est rejouée après reprise, les doublons éventuels étant ignorés par l'unicité d'inbox

### Requirement: Enveloppe d'événement normalisée
Le relais SHALL normaliser chaque ligne d'outbox en une enveloppe interne versionnée contenant `sourceModule`, `eventId`, `eventType`, `schemaVersion`, `occurredAt`, `aggregateType`, `aggregateId`, `idempotencyKey`, `correlationId?` et `payload` inchangé. Les payloads et tables d'outbox M1/M2 MUST NOT être modifiés.

#### Scenario: Événement M1 normalisé
- **WHEN** le relais lit une ligne `WorkflowRequested.v1` de l'outbox `github_integration`
- **THEN** l'enveloppe reprend `eventType=WorkflowRequested`, `schemaVersion=1`, la clé d'idempotence du payload, la corrélation du payload et le payload d'origine inchangé

#### Scenario: Événement M2 normalisé
- **WHEN** le relais lit un événement `ArtifactApproved` de l'outbox `specification`
- **THEN** l'enveloppe porte `sourceModule=specification`, l'identifiant de la ligne d'outbox et le payload M2 inchangé

#### Scenario: Table d'événements M2 non consommée
- **WHEN** le relais M2 lit les événements à remettre
- **THEN** il lit uniquement l'outbox `specification.outbox_events` et ne traite pas `sdd_events` comme une seconde source

### Requirement: Livraison au moins une fois et idempotence des effets
Le système SHALL garantir une livraison au moins une fois : un même événement peut être remis ou traité plusieurs fois, mais ses effets métier MUST être idempotents. Le système MUST NOT promettre une livraison exactly-once.

#### Scenario: Redélivrance après crash
- **WHEN** le relais ou un worker s'arrête après une remise ou un traitement partiellement confirmé
- **THEN** l'événement peut être livré ou traité à nouveau sans produire un second effet métier

#### Scenario: Effet unique
- **WHEN** le même événement est traité deux fois par un consommateur
- **THEN** l'état final est identique à un traitement unique et aucune transition, entité ou événement métier supplémentaire n'est créé

### Requirement: Inbox par consommateur et déduplication
Chaque consommateur SHALL disposer d'une inbox transactionnelle indexée par `(consumerName, sourceModule, sourceEventId)` ; l'insertion d'un doublon MUST être ignorée sans erreur et la consommation d'un consommateur MUST être indépendante de celle des autres consommateurs.

#### Scenario: Handoff dupliqué
- **WHEN** le relais remet deux fois le même événement au même consommateur
- **THEN** une seule ligne d'inbox existe et le doublon est ignoré

#### Scenario: Deux consommateurs différents
- **WHEN** un événement est destiné à deux consommateurs abonnés
- **THEN** chacun dispose de sa propre entrée d'inbox et d'un traitement indépendant

### Requirement: Atomicité entre effet métier et confirmation d'inbox
Le worker SHALL exécuter les mutations métier, l'écriture des événements de sortie du consommateur et le marquage `PROCESSED` de l'inbox dans une même transaction PostgreSQL ; en cas d'échec ou de crash avant commit, MUST aucun effet partiel ne subsister et l'événement reste à traiter.

#### Scenario: Crash avant commit
- **WHEN** le worker s'arrête après avoir modifié des agrégats mais avant le commit
- **THEN** la transaction est annulée, l'inbox n'est pas `PROCESSED` et l'événement est retraité après reprise

#### Scenario: Commit réussi
- **WHEN** l'effet métier réussit et la transaction d'inbox est validée
- **THEN** l'état métier, les événements de sortie et le statut `PROCESSED` deviennent visibles ensemble

### Requirement: Claim avec lease et fencing
Le worker SHALL réclamer les messages dus avec `FOR UPDATE SKIP LOCKED` et un lease portant un jeton de fencing monotone (`leaseEpoch`), un propriétaire et une échéance ; la confirmation finale MUST vérifier `leaseEpoch` et le propriétaire afin qu'un worker expiré ne puisse jamais valider ses effets métier.

#### Scenario: Un seul worker réclame un message
- **WHEN** plusieurs workers tentent de réclamer simultanément le même message d'inbox
- **THEN** un seul obtient le lease et les autres ne le traitent pas en parallèle

#### Scenario: Lease perdu avant commit
- **WHEN** un worker tente de confirmer alors que son lease a expiré et été repris par un autre worker avec un `leaseEpoch` supérieur
- **THEN** la mise à jour conditionnelle de l'inbox n'affecte aucune ligne, le worker lève une erreur de lease perdu et sa transaction complète (effets métier inclus) est annulée ; seul le worker détenant le lease courant peut confirmer

#### Scenario: Effets métier jamais visibles sans confirmation
- **WHEN** un worker a écrit des agrégats métier dans sa transaction mais échoue au contrôle de fencing avant le commit
- **THEN** le rollback annule simultanément les agrégats, les événements de sortie et l'inbox, et aucun effet métier n'est visible

### Requirement: Retry borné avec backoff et jitter
Les erreurs transitoires SHALL déclencher une nouvelle tentative planifiée avec backoff exponentiel et jitter jusqu'à un nombre maximal configurable ; les erreurs permanentes MUST ne pas être retentées. Les tentatives, la prochaine échéance et la dernière erreur normalisée MUST être persistées.

#### Scenario: Erreur transitoire
- **WHEN** un handler échoue avec une erreur classée transitoire
- **THEN** le message repasse en attente avec une échéance future calculée par backoff et jitter, et le compteur de tentatives est incrémenté

#### Scenario: Erreur permanente
- **WHEN** un handler échoue avec une erreur classée permanente
- **THEN** aucune nouvelle tentative n'est planifiée et le message est orienté vers la Dead Letter Queue

#### Scenario: Tentatives épuisées
- **WHEN** le nombre maximal de tentatives est atteint
- **THEN** le message est placé en Dead Letter Queue et n'est plus repris automatiquement

### Requirement: Validation des événements et Dead Letter Queue
Avant tout effet métier, le consommateur SHALL valider le type d'événement, la version de schéma supportée et le payload ; un événement invalide, incompatible ou en échec permanent MUST être isolé en Dead Letter Queue avec son enveloppe, son motif normalisé et sa tentative, sans bloquer les événements suivants.

#### Scenario: Version de schéma non supportée
- **WHEN** un consommateur reçoit une version de schéma qu'il ne supporte pas
- **THEN** l'événement est placé en Dead Letter Queue sans effet métier et une alerte est émise

#### Scenario: Payload invalide
- **WHEN** le payload d'un événement ne respecte pas le contrat attendu
- **THEN** l'événement est placé en Dead Letter Queue sans mutation métier

#### Scenario: Flux non bloqué
- **WHEN** un événement est en Dead Letter Queue pour un consommateur
- **THEN** les événements suivants du même consommateur continuent d'être traités

### Requirement: Recovery après redémarrage
Tout état de consommation SHALL être persisté en PostgreSQL sans dépendance à une mémoire de processus ; au démarrage et périodiquement, le système MUST reprendre les événements non publiés, les messages en attente échus et les leases expirés, de manière idempotente.

#### Scenario: Redémarrage avec messages en cours
- **WHEN** l'application redémarre alors que des messages sont `PROCESSING` avec un lease expiré
- **THEN** un worker les reprend après expiration du lease et les traite selon la politique de retry

#### Scenario: Outbox non publiée
- **WHEN** l'application redémarre avec des lignes d'outbox `published_at IS NULL`
- **THEN** le relais reprend leur remise sans perte ni doublon d'effet

### Requirement: Réconciliation et détection des incohérences
Le système SHALL fournir des vérifications de réconciliation détectant les événements d'outbox non publiés au-delà d'un seuil, les messages d'inbox en retard ou bloqués, les leases expirés non repris, les messages en Dead Letter Queue et les écarts entre états métier attendus et persistés. Les corrections automatiques MUST être idempotentes et ne doivent jamais contourner les règles métier.

#### Scenario: Outbox en retard
- **WHEN** une ligne d'outbox reste non publiée au-delà du seuil configuré
- **THEN** une alerte de réconciliation est émise avec la source, le type d'événement et l'âge

#### Scenario: Traitement bloqué
- **WHEN** un message d'inbox reste `PROCESSING` ou en attente au-delà du seuil configuré
- **THEN** la réconciliation le signale à l'exploitation

### Requirement: Corrélation et causation
L'enveloppe SHALL propager `correlationId` et `causationId?` de bout en bout ; lorsque l'événement source n'en fournit pas, le système MUST appliquer une règle déterministe documentée sans modifier le payload et permettre aux consommateurs de résoudre le contexte métier via des ports publiés.

#### Scenario: Corrélation M1
- **WHEN** un `WorkflowRequested.v1` est remis au consommateur workflow
- **THEN** la corrélation du payload est conservée dans l'enveloppe, les logs, les traces et les événements émis en conséquence

#### Scenario: Événement M2 sans corrélation
- **WHEN** un événement M2 ne contient pas de corrélation explicite
- **THEN** une corrélation déterministe est appliquée et le consommateur résout le workflow concerné via le port de lecture du SDD Engine

### Requirement: Compatibilité des versions d'événements
Chaque consommateur SHALL déclarer les types et versions de schéma supportés ; une évolution additive MUST préserver la même version et une rupture MUST créer une nouvelle version, sans modifier les contrats M1/M2 existants ni rejouer silencieusement un événement incompatible.

#### Scenario: Évolution additive
- **WHEN** un champ optionnel est ajouté au payload d'un événement sans changement de version
- **THEN** les consommateurs existants continuent de traiter l'événement

#### Scenario: Rupture de contrat
- **WHEN** un producteur publie une nouvelle version incompatible d'un événement
- **THEN** les consommateurs qui ne la supportent pas la placent en Dead Letter Queue et les consommateurs compatibles continuent de la traiter

### Requirement: Rejeu opérationnel depuis la Dead Letter Queue
Un opérateur autorisé SHALL pouvoir inspecter et rejouer un message en Dead Letter Queue via une commande auditée et idempotente ; le rejeu MUST repasser par la validation et les mêmes règles de traitement sans contourner l'idempotence ni les autorisations.

#### Scenario: Rejeu après correction d'adaptateur
- **WHEN** un opérateur rejoue un message échoué pour version de schéma après déploiement du support
- **THEN** le message repasse en attente, est traité une seule fois et l'action est auditée

#### Scenario: Rejeu par un acteur non autorisé
- **WHEN** un acteur non habilité tente de rejouer un message
- **THEN** la commande est refusée et auditée

### Requirement: Observabilité de la consommation
Le service de consommation SHALL émettre des logs structurés, des traces OpenTelemetry et des métriques couvrant l'enveloppe, le consommateur, les tentatives, la latence de traitement, le lag d'outbox, les messages en attente, les retries, les leases expirés et la Dead Letter Queue ; aucun secret ni contenu sensible ne MUST être journalisé.

#### Scenario: Trace de traitement
- **WHEN** un message d'inbox est traité
- **THEN** une trace relie la remise, la réclamation du lease, le traitement métier et la confirmation, avec les identifiants d'événement, de consommateur et de workflow

#### Scenario: Alerte sur messages bloqués
- **WHEN** le nombre de messages en Dead Letter Queue ou l'âge du plus ancien message en attente dépasse un seuil configuré
- **THEN** une alerte est émise vers le système d'observabilité

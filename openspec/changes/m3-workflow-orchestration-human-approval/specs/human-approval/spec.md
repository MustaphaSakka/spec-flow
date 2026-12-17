# Spec Delta — Human Approval (M3)

## ADDED Requirements

### Requirement: Bounded context indépendant de gestion des approbations
Le système SHALL fournir un bounded context `Human Approval` autonome responsable des demandes, décisions, expirations et révocations ; il MUST NOT dépendre du domaine du SDD Engine ou de l'orchestrateur et MUST exposer des services applicatifs et événements contractualisés.

#### Scenario: Service autonome
- **WHEN** une demande d'approbation est créée via le service applicatif de Human Approval
- **THEN** la demande, son historique et ses événements sont gérés dans le schéma et le modèle propres à ce contexte, sans accès aux tables du SDD Engine ou du workflow

#### Scenario: Évolution des consommateurs
- **WHEN** un consommateur (SDD Engine ou workflow) change de version interne
- **THEN** le contrat d'intégration de Human Approval reste stable tant que sa version de schéma est supportée

### Requirement: Demande d'approbation typée et contextualisée
Toute demande SHALL cibler précisément soit un artefact (`ARTIFACT` avec `ArtifactRef` exact, hash et `schemaVersion`), soit une porte de workflow (`WORKFLOW_GATE` avec `workflowRunId`, clé de porte et hash d'entrée), et MUST porter le demandeur, la politique versionnée, l'échéance, la corrélation et une clé d'idempotence.

#### Scenario: Demande d'approbation d'artefact
- **WHEN** le SDD Engine demande l'approbation d'une version d'artefact
- **THEN** la demande référence l'identifiant de l'artefact, sa version, son hash, sa version de schéma, le scope et la version de politique

#### Scenario: Demande de porte de workflow
- **WHEN** l'orchestrateur demande une approbation pour une porte de workflow
- **THEN** la demande référence le workflow, la clé de porte et le hash exact du contexte soumis à décision

#### Scenario: Demande incomplète
- **WHEN** une demande ne fournit pas de cible exacte ou de politique applicable
- **THEN** la commande est refusée et aucune demande n'est créée

### Requirement: Cycle de vie explicite des demandes d'approbation
Une demande d'approbation SHALL suivre les états `PENDING → APPROVED | REJECTED | EXPIRED | REVOKED` ; seules les transitions autorisées MUST être appliquées, une décision finale MUST être unique et un état terminal MUST ne plus accepter de décision.

#### Scenario: Décision sur demande en attente
- **WHEN** un approbateur autorisé valide une demande `PENDING`
- **THEN** la demande passe à `APPROVED` avec l'identité de l'approbateur, la décision, l'horodatage et le motif éventuel

#### Scenario: Seconde décision
- **WHEN** une seconde décision est soumise pour une demande déjà `APPROVED`
- **THEN** la commande est rejetée avec un conflit et la décision d'origine reste inchangée

#### Scenario: Décision après expiration
- **WHEN** une décision est soumise après l'échéance d'une demande `EXPIRED`
- **THEN** la décision est refusée et la demande reste `EXPIRED`

### Requirement: Décision humaine authentifiée et autorisée
Toute décision SHALL être prise par un humain identifié via un port d'identité et autorisé selon la politique pour le scope et le type de cible ; un agent MUST NOT pouvoir approuver, rejeter ou révoquer, et l'approbateur MUST être enregistré dans la décision.

#### Scenario: Décision autorisée
- **WHEN** un humain authentifié disposant du rôle requis approuve une demande dans son périmètre
- **THEN** la décision est enregistrée avec son identité, son rôle, le hash de la cible et l'horodatage

#### Scenario: Rôle insuffisant
- **WHEN** un humain authentifié ne dispose pas du rôle ou du périmètre requis
- **THEN** la décision est refusée avec un refus d'autorisation et la tentative est auditée

#### Scenario: Tentative par un agent
- **WHEN** un acteur de type agent tente d'approuver, de rejeter ou de révoquer une demande
- **THEN** la commande est refusée et auditée

### Requirement: Séparation stricte des statuts artefact, approbation et workflow
Le statut d'une demande d'approbation SHALL être distinct du statut de l'artefact SDD et de l'état du workflow ; Human Approval MUST NOT modifier directement un artefact ou un workflow et MUST uniquement produire des décisions et événements permettant à leurs propriétaires d'agir.

#### Scenario: Approbation d'une demande d'artefact
- **WHEN** une demande liée à un artefact passe à `APPROVED`
- **THEN** Human Approval émet l'événement d'approbation sans modifier l'artefact ni le workflow, laissant le SDD Engine enregistrer la liaison et changer le statut de l'artefact

#### Scenario: Approbation d'une porte de workflow
- **WHEN** une demande `WORKFLOW_GATE` est approuvée
- **THEN** seul l'orchestrateur peut appliquer la transition correspondante après consommation de l'événement

### Requirement: Expiration automatique des demandes et approbations
Chaque demande SHALL porter une échéance ; un traitement planifié idempotent MUST passer à `EXPIRED` les demandes en attente échues et les approbations dont la validité est dépassée, en émettant l'événement correspondant.

#### Scenario: Demande en attente expirée
- **WHEN** une demande `PENDING` atteint son échéance sans décision
- **THEN** elle passe à `EXPIRED`, l'événement `ApprovalExpired` est écrit dans l'outbox et une nouvelle décision devient impossible

#### Scenario: Approbation expirée après validation
- **WHEN** une demande `APPROVED` dépasse sa durée de validité
- **THEN** elle passe à `EXPIRED` ou est marquée non valide par l'échéance et l'événement d'expiration est émis pour invalidation en aval

#### Scenario: Expiration rejouée
- **WHEN** le traitement d'expiration est exécuté deux fois sur la même demande
- **THEN** une seule transition et un seul événement sont produits

### Requirement: Révocation et invalidation
Un humain autorisé SHALL pouvoir révoquer une approbation ou une demande en attente avec un motif ; la révocation MUST passer la demande à `REVOKED`, conserver l'historique et émettre `ApprovalRevoked` pour que les propriétaires concernés invalident leurs usages.

#### Scenario: Révocation d'une approbation valide
- **WHEN** un mainteneur autorisé révoque une demande `APPROVED` avec un motif
- **THEN** la demande passe à `REVOKED`, son historique est conservé et l'événement `ApprovalRevoked` est émis

#### Scenario: Révocation d'une demande déjà révoquée
- **WHEN** une seconde révocation est demandée pour la même demande
- **THEN** l'opération est idempotente ou rejetée selon la clé d'idempotence, sans second événement

### Requirement: Politiques et seuils d'approbation par port versionné
Human Approval SHALL obtenir les règles d'approbation (rôles autorisés, `four-eyes`, portes requises, échéances, seuils de risque) via un port de politique versionné ou un instantané de politique publié ; les règles métier de seuil MUST NOT être codées en dur dans le contexte.

#### Scenario: Instantané de politique
- **WHEN** une demande est créée
- **THEN** elle référence la version exacte de la politique appliquée et les règles utilisées restent reproductibles même après publication d'une nouvelle version

#### Scenario: Double validation exigée
- **WHEN** la politique applicable exige `four-eyes`
- **THEN** une décision de l'auteur de la proposition ou de la même personne que le demandeur humain est refusée

#### Scenario: Politique indisponible
- **WHEN** la politique ou le port d'évaluation est indisponible au moment d'une décision
- **THEN** la décision est refusée en mode fail-closed et l'incident est journalisé

### Requirement: Authentification et identité déléguées
Human Approval SHALL déléguer la vérification d'identité à un port d'identité externe (fournisseur OIDC ou équivalent à trancher, OQ-04) et MUST ne jamais stocker de mot de passe, jeton ou secret d'authentification ; seules des références d'identité minimales MUST être conservées.

#### Scenario: Principal authentifié
- **WHEN** une commande humaine arrive avec un jeton ou une session vérifiée par le port d'identité
- **THEN** Human Approval reçoit un principal authentifié (sujet, rôles) sans manipuler le secret d'authentification

#### Scenario: Identité invalide
- **WHEN** l'identité ne peut pas être vérifiée
- **THEN** la commande est rejetée avec un refus d'authentification et aucun identifiant sensible n'est journalisé

### Requirement: Intégration avec le port ApprovalGateway du SDD Engine
Un adaptateur d'intégration SHALL implémenter le port `ApprovalGateway` exposé par le SDD Engine en déléguant la création des demandes et la lecture des décisions aux services applicatifs de Human Approval, sans dépendance directe entre les domaines et sans modification du contrat M2.

#### Scenario: Demande créée depuis le SDD Engine
- **WHEN** le SDD Engine appelle `request_approval` avec la référence exacte de l'artefact
- **THEN** l'adaptateur crée ou retrouve de façon idempotente une demande `ARTIFACT` dans Human Approval et retourne sa référence

#### Scenario: Lecture d'une décision
- **WHEN** le SDD Engine interroge `get_decision` pour une référence de demande
- **THEN** l'adaptateur retourne la décision, son auteur, sa date et son échéance, ou `None` si la demande est encore en attente

#### Scenario: Contrat M2 préservé
- **WHEN** l'intégration est branchée
- **THEN** les signatures et les comportements des commandes M2 existantes ne sont pas modifiés et l'adaptateur réside côté composition/infrastructure

### Requirement: Pont des décisions, expirations et révocations vers le SDD Engine
Les événements `ApprovalGranted`, `ApprovalRejected`, `ApprovalExpired` et `ApprovalRevoked` ciblant `ARTIFACT` SHALL être consommés par un pont idempotent invoquant les commandes M2 (`ApplyApprovalDecision`, `RevokeApproval`, et l'extension additive acceptée `ExpireApprovalBinding` (ADR-0024) pour une expiration post-approbation), avec acteur `SYSTEM` et résolution de version via `GetArtifact`.

#### Scenario: Décision transmise au SDD Engine
- **WHEN** un événement `ApprovalGranted` pour un artefact est traité par le pont
- **THEN** le SDD Engine enregistre la liaison d'approbation pour le hash exact et émet son événement de cycle de vie d'artefact

#### Scenario: Rejet ou expiration transmis
- **WHEN** un événement `ApprovalRejected` ou `ApprovalExpired` pour un artefact est traité
- **THEN** le pont met à jour le SDD Engine de façon idempotente et l'artefact ne devient pas approuvé

#### Scenario: Révocation après approbation
- **WHEN** un événement `ApprovalRevoked` concerne une approbation d'artefact déjà enregistrée
- **THEN** le pont invoque la commande de révocation existante du SDD Engine, qui émet l'invalidation avec le statut `REVOKED`

#### Scenario: Expiration après approbation
- **WHEN** un événement `ApprovalExpired` concerne une approbation d'artefact déjà enregistrée
- **THEN** le pont invoque l'extension additive acceptée `ExpireApprovalBinding` (ADR-0024) qui passe la liaison à `EXPIRED` et émet `ApprovalBindingInvalidated` avec le statut `EXPIRED`, jamais `REVOKED`

#### Scenario: Expiration avant décision
- **WHEN** un événement `ApprovalExpired` concerne une demande restée `PENDING` sans liaison M2
- **THEN** le pont n'invoque aucune commande SDD et l'orchestrateur traite l'expiration de la porte concernée

#### Scenario: Échec du pont
- **WHEN** le SDD Engine est indisponible lors du traitement d'un événement d'approbation
- **THEN** la livraison est retentée par la stratégie commune puis isolée en Dead Letter Queue si l'échec persiste

### Requirement: Événements d'approbation versionnés
Human Approval SHALL écrire dans son outbox les événements versionnés `ApprovalRequested`, `ApprovalGranted`, `ApprovalRejected`, `ApprovalExpired` et `ApprovalRevoked` avec la référence de demande, le type et la référence exacte de cible, le statut, l'identité de l'acteur le cas échéant, l'horodatage, la version de politique et la corrélation, sans secret.

#### Scenario: Événement de demande
- **WHEN** une demande est créée
- **THEN** un événement `ApprovalRequested` versionné est écrit dans l'outbox dans la même transaction que la demande

#### Scenario: Événement de décision
- **WHEN** une demande passe à `APPROVED` ou `REJECTED`
- **THEN** l'événement correspondant est écrit dans l'outbox avec l'identité de l'approbateur et la référence exacte de cible

#### Scenario: Aucune fuite de secret
- **WHEN** un événement d'approbation est sérialisé
- **THEN** il ne contient ni jeton, ni mot de passe, ni donnée d'authentification sensible

### Requirement: Idempotence et concurrence des commandes d'approbation
Les commandes de création, décision, expiration et révocation SHALL être idempotentes par clé et protégées contre les décisions concurrentes par une mise à jour conditionnelle de statut ; un conflit MUST être explicite sans double décision ni double événement.

#### Scenario: Création dupliquée
- **WHEN** la même demande est soumise deux fois avec la même clé d'idempotence
- **THEN** une seule demande est créée et la seconde requête retourne la demande existante

#### Scenario: Décisions concurrentes
- **WHEN** deux approbateurs décident simultanément d'une même demande `PENDING`
- **THEN** une seule décision est enregistrée et l'autre échoue avec un conflit sans second événement

### Requirement: Historique, audit et requêtes d'exploitation
Human Approval SHALL conserver un historique append-only de toutes les demandes, décisions, expirations et révocations corrélé aux acteurs et aux cibles, alimenter l'audit, et exposer des requêtes de consultation (statut, demandes en attente, échéances) ainsi que des métriques d'attente, d'expiration et de décision.

#### Scenario: Reconstruction d'une décision
- **WHEN** une décision est auditée
- **THEN** l'historique permet de retrouver la demande, la cible exacte, l'approbateur, la décision, le motif, l'échéance et la corrélation

#### Scenario: Altération de l'audit
- **WHEN** une entrée d'audit est altérée après écriture
- **THEN** la vérification d'intégrité la détecte et la signale

#### Scenario: Alerte sur demandes en attente
- **WHEN** une demande reste en attente au-delà d'un seuil configuré
- **THEN** une métrique et une alerte signalent la demande et sa cible

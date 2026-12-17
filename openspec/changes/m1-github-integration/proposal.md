# Proposal — M1 : Intégration GitHub (réception et préparation des workflows)

## Why

M0 a défini l'architecture et la machine à états, mais aucune entrée réelle du système n'existe : SpecFlow ne peut pas encore recevoir un événement GitHub, décider si une Issue déclenche un travail, ni préparer la création d'un `WorkflowRun`. M1 fournit le premier module fonctionnel — une frontière d'ingestion fiable et sécurisée — sans empiéter sur l'orchestrateur, les agents ou les LLM (M2+).

Sans cette étape, les exigences M0 de création de workflow à partir d'une Issue (FR-01), de protection contre les contenus non fiables et de traçabilité des décisions restent non satisfaites et non testables.

## What Changes

- Créer le module hexagonal `github_integration` (domaine, application, adaptateurs entrants/sortants) sans dépendance du domaine à FastAPI, Pydantic ou un SDK GitHub.
- Exposer un endpoint de réception des webhooks GitHub (`POST /webhooks/github`) sauvegardant le corps brut pour vérification cryptographique.
- Vérifier les signatures **HMAC SHA-256** (`X-Hub-Signature-256`) en temps constant, avec support de rotation de secret (secret courant + précédent), avant tout parsing ou effet.
- Valider strictement en-têtes et payload avec des contrats Pydantic aux frontières ; détecter les événements `issues` pertinents (`opened`, `labeled`, `reopened`).
- Vérifier l'identité du dépôt et de l'installation contre un registre de dépôts autorisés.
- Appliquer une politique d'activation **opt-in par label dédié** (configurable par dépôt, défaut `specflow`) : Issue ouverte, dépôt actif, label présent.
- Normaliser l'Issue en objets métier (`IssueSnapshot`, `IssueIntake`, `WebhookDelivery`) en traitant le contenu comme donnée non fiable.
- Garantir l'idempotence : unicité du `X-GitHub-Delivery`, unicité d'un intake par `(repository_id, issue_number)` (OQ-08), aucune duplication d'événement de sortie.
- Persister de façon transactionnelle livraisons, intakes et **outbox** dans PostgreSQL ; émettre un événement versionné `WorkflowRequested.v1` préparant la création du futur `WorkflowRun` (aucun orchestrateur implémenté).
- Encadrer erreurs et journalisation : codes HTTP explicites, logs structurés corrélés sans contenu ni secret.
- Arbitrer OQ-08, OQ-09 et OQ-13 par des ADR ; documenter GitHub App, contrats, diagrammes de séquence et stratégie de tests.

## Capabilities

### New Capabilities

- `github-integration`: réception sécurisée des webhooks GitHub, validation cryptographique et structurelle, détection et activation des Issues, normalisation métier, idempotence, persistance transactionnelle et émission durable de `WorkflowRequested`.

### Modified Capabilities

Aucune : M0 est archivé (53 exigences dans `openspec/specs/`) ; M1 ajoute une capacité d'ingestion sans modifier le comportement des capacités existantes.

## Impact

- Nouveau module cible `github_integration` (implémentation différée après validation de cette proposition) et migration PostgreSQL dédiée.
- Nouveaux ADR-0012 (ingestion GitHub et outbox), ADR-0013 (activation et concurrence par Issue), ADR-0014 (persistance et outillage).
- Documentation : `docs/architecture/github-integration.md`, `docs/integrations/github-app.md`, mises à jour ciblées du domaine, de l'architecture, des questions ouvertes et du README.
- Aucun agent, LLM, orchestrateur, `WorkflowRun` ni création de PR n'est implémenté en M1.
- Le contenu des Issues reste non fiable et n'est jamais interprété comme instruction.

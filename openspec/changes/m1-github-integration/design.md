# Design — M1 : Intégration GitHub

## Context

Voir `proposal.md` et `specs/github-integration/spec.md`. M0 est validé et archivé : `openspec/specs/` contient les 53 exigences de référence. M1 crée le premier module fonctionnel, `github_integration`, chargé de transformer un webhook GitHub d'Issue en un `WorkflowRequested` durable, sans implémenter l'orchestrateur ni les agents. Les décisions détaillées sont consignées dans les ADR-0012 à 0014 et les contrats/diagrammes dans `docs/architecture/github-integration.md` et `docs/integrations/github-app.md`.

## Goals / Non-Goals

**Goals:**
- Frontière d'ingestion sécurisée : signature HMAC SHA-256 vérifiée avant tout parsing, validation stricte Pydantic aux frontières, contenu non fiable isolé.
- Activation opt-in par label configurable, dépôt et installation autorisés.
- Idempotence de bout en bout : livraison, Issue, événement sortant.
- Persistance transactionnelle PostgreSQL (livraison + intake + outbox) et reprise propre sur conflits.
- Contrats explicites (HTTP, application, événement `WorkflowRequested.v1`, tables logiques) et tests unitaires, intégration PostgreSQL et frontières architecturales.
- Décisions OQ-08, OQ-09, OQ-13 documentées en ADR.

**Non-Goals:**
- Créer `WorkflowRun`, implémenter la machine à états ou l'orchestrateur (M2).
- Agents, LLM, prompts, bac à sable, revue, PR.
- Appels sortants à l'API GitHub (branches, commits, PR) — seule la configuration GitHub App et la réception sont couvertes.
- API d'administration des dépôts/politiques ; le registre est configuré/seeded.
- Dispatcheur d'outbox et consommation aval (portées M2) : M1 persiste l'outbox de façon durable.
- Archivage du payload brut ou ré-exécution après fin de workflow.

## Decisions

### D1 — Module `github_integration` et découpage hexagonal
Nouveau module Supporting, propriétaire du schéma PostgreSQL `github_integration`, aligné sur les règles M0 (ADR-0001). Couches :
- `domain/` : modèles et règles en Python standard uniquement (aucune dépendance FastAPI, Pydantic, SQLAlchemy, SDK GitHub).
- `application/` : cas d'usage et **ports** (`Protocol`/ABC), DTO internes en dataclasses.
- `adapters/inbound/` : routeur FastAPI, schémas Pydantic de requête/réponse et décodage du payload GitHub (`issues`), mapping d'erreurs HTTP.
- `adapters/outbound/` : dépôts PostgreSQL, Unit of Work, outbox, vérificateur HMAC, horloge/ID, journalisation.
- `bootstrap/` : configuration (`pydantic-settings`), composition root, fabrique FastAPI.

Règles vérifiées par tests d'architecture : `domain` n'importe ni `application`, ni `adapters`, ni Pydantic/FastAPI/SQLAlchemy ; `application` n'importe aucun adaptateur ; seul `bootstrap` assemble les implémentations.

### D2 — Ordre de traitement et frontières Pydantic
Le cas d'usage `ReceiveGitHubWebhook` reçoit une requête brute (en-têtes + `bytes`) et applique strictement l'ordre suivant :

1. **Contrôles transport** (adaptateur) : taille ≤ limite (défaut 1 Mio, `413`), `Content-Type` JSON (`415`).
2. **Vérification de signature** via le port `WebhookSignatureVerifier` sur le corps brut, **avant** tout parsing Pydantic ou accès base (`401` si absent/invalide).
3. **Décodage/validation** du payload via le port `GitHubWebhookDecoder` implémenté par des modèles Pydantic stricts (sous-ensemble `issues`), (`400` si malformé).
4. **Transaction PostgreSQL** : idempotence livraison → événement/action relevant → dépôt/installation autorisés → politique d'activation → normalisation → création éventuelle de l'intake + outbox → commit.
5. **Réponse** `202` avec résultat structuré (`accepted`, `duplicate`, `ignored`) ou code d'erreur.

Les modèles Pydantic vivent dans `adapters/inbound/` (et le contrat d'événement sortant dans `application/contracts/` ou `shared/contracts/`) ; le domaine ne manipule que des value objects/dataclasses. Aucun modèle Pydantic de transport n'entre dans le domaine.

### D3 — Vérification cryptographique et rejeux
- Algorithme : HMAC-SHA-256 du **corps brut exact** avec le secret webhook ; en-tête `X-Hub-Signature-256: sha256=<hex>` ; comparaison en temps constant (`hmac.compare_digest`). Implémentation stdlib (`hmac`, `hashlib`), aucun SDK GitHub.
- **Rotation** : secret courant `GITHUB_WEBHOOK_SECRET` + secret précédent optionnel `GITHUB_WEBHOOK_SECRET_PREVIOUS` ; acceptation si l'un correspond.
- **Échec fermé** : absence de secret courant au démarrage → échec du démarrage ; signature absente/malformée/invalide → `401` sans parsing, sans persistance métier.
- **Rejeux** : GitHub n'inclut pas d'horodatage signé ; l'idempotence repose sur l'unicité de `X-GitHub-Delivery` (rejeu de la même livraison = no-op `202`). Rejouer un contenu modifié exige le secret.
- En-têtes validés : `X-GitHub-Event == issues` (sinon événement ignoré), `X-GitHub-Delivery` requis et borné, `X-GitHub-Hook-Installation-Target-Type` / `-Target-ID` vérifiés contre la configuration GitHub App s'ils sont présents.
- Secret géré via le port `SecretProvider` (adaptateur env/gestionnaire de secrets) ; jamais journalisé, stocké ou exposé.

### D4 — Modèle de domaine
Agrégats et objets (détails dans `docs/domain/domain-model.md`) :
- `WebhookDelivery` (agrégat d'enregistrement/idempotence) : `DeliveryId`, type/action, références dépôt/installation, hash du payload, `Outcome` (`ACCEPTED_FOR_WORKFLOW`, `IGNORED`, `DUPLICATE`, `REJECTED_POLICY`, `REJECTED_AUTH`), motif, `correlationId`, horodatages. Invariant : un `deliveryId` est unique et son résultat est terminal.
- `IssueIntake` (agrégat racine) : `IntakeId`, dépôt/installation enregistrés, `IssueSnapshot` immuable, `ActivationDecision` (label, règle, version de politique), `idempotencyKey`, `sourceDeliveryId`, statut `ACCEPTED_FOR_WORKFLOW`. Invariants : unique par `(repositoryId, issueNumber)`, Issue ouverte et label présent, contenu traité comme données.
- `RegisteredRepository` (entité de configuration) : `RepositoryId`, `InstallationId`, `FullName`, branche par défaut, `ActivationLabel`, `Active`, `PolicyVersion`.
- Value objects : `RepositoryId`, `InstallationId`, `IssueNumber`, `DeliveryId`, `RepositoryRef`, `LabelName`, `IssueSnapshot` (champs bornés, texte non fiable), `ActivationPolicy`, `ActivationDecision`, `PayloadHash`.
- Événement métier/outbox : `WorkflowRequested` (contrat versionné `WorkflowRequested.v1`).

Le contenu de l'Issue (titre, corps, labels, auteur) est conservé dans le snapshot comme texte de données, jamais interprété, exécuté ou utilisé pour modifier une règle. Aucun prompt n'existe en M1.

### D5 — Activation opt-in par label (OQ-09)
La politique d'activation est portée par la configuration du dépôt (`ActivationPolicy`) :
- dépôt enregistré et actif ; installation et application cibles conformes ;
- événement `issues` avec action ∈ `{opened, labeled, reopened}` ;
- Issue `state == open` ;
- label d'activation présent dans `issue.labels` (défaut `specflow`, surchargeable par dépôt).

Une Issue sans label, fermée, ou une action non déclenchante est enregistrée comme ignorée. Le retrait du label après activation n'annule pas l'intake en M1. Une activation sur `opened` portant déjà le label est valide (aucune exigence d'attendre `labeled`). Justification et alternatives (toutes les Issues, opt-in par mention, commande manuelle) : ADR-0013.

### D6 — Concurrence par Issue et idempotence (OQ-08)
- **Livraison** : `webhook_deliveries.delivery_id` UUID/text en clé primaire ; insertion « claim » unique. En cas de conflit, retour du résultat existant (`duplicate`) sans autre effet.
- **Issue** : contrainte unique `(repository_id, issue_number)` sur `issue_intakes` + clé d'idempotence déterministe `github:issue:{repository_id}:{issue_number}`. En cas de conflit (deux livraisons déclenchantes concurrentes), la transaction du perdant est annulée ou convertie en enregistrement de livraison `DUPLICATE_ISSUE` sans outbox, puis réponse `202 duplicate` (pas de `500`).
- **Outbox** : une seule ligne `WorkflowRequested` par intake, reliée par `aggregate_id = intake_id` (contrainte unique `(aggregate_type, aggregate_id, event_type)`).
- **Portée** : un seul intake par Issue, indépendamment de l'état futur du workflow. La ré-exécution après un workflow terminé (nouveau cycle) est hors M1 (OQ-15) et devra être versionnée ; la contrainte partielle « un workflow actif par Issue » sera du ressort du module `workflow` en M2. Décision : ADR-0013.

### D7 — Persistance, transactions et outillage (OQ-13)
- **PostgreSQL** schéma `github_integration`, propriété exclusive du module. Tables logiques :
  - `registered_repositories` (`repository_id` PK, `installation_id`, `full_name` unique, `default_branch`, `activation_label`, `active`, `policy_version`, horodatages) — alimentée par configuration/seed en M1, sans API d'administration.
  - `webhook_deliveries` (`delivery_id` PK, `event_type`, `action`, `repository_id`, `installation_id`, `payload_hash`, `outcome`, `reason`, `intake_id` nullable, `received_at`, `processed_at`, `correlation_id`) — le payload brut n'est **pas** stocké.
  - `issue_intakes` (`id` PK, `repository_id`, `issue_number`, `idempotency_key` unique, `issue_snapshot` jsonb, `activation_label`, `policy_version`, `source_delivery_id`, `status`, `created_at`, unique `(repository_id, issue_number)`).
  - `outbox_events` (`id` PK, `aggregate_type`, `aggregate_id`, `event_type`, `schema_version`, `payload` jsonb, `occurred_at`, `published_at`, `attempts`).
- **Unité de travail** : le cas d'usage ouvre une transaction unique couvrant la réclamation de livraison, l'intake et l'outbox. Échec → rollback intégral → `500`. Pas de transaction distribuée.
- **Stack** : Python 3.12, SQLAlchemy 2.0 **Core** (SQL explicite, mapping manuel domaine ↔ tables) + **psycopg 3** (synchrone ; route FastAPI synchrone exécutée dans le threadpool) + **Alembic** pour les migrations versionnées (une migration initiale M1). Ce choix privilégie la simplicité, la clarté transactionnelle et la testabilité ; une bascule async pourra se faire derrière les ports sans toucher domaine/application.
- **Config** : `pydantic-settings` pour l'environnement ; `DATABASE_URL`, `GITHUB_WEBHOOK_SECRET`, `GITHUB_WEBHOOK_SECRET_PREVIOUS` (optionnel), `GITHUB_APP_ID` (optionnel), `WEBHOOK_MAX_BODY_BYTES` (défaut 1 Mio), `WEBHOOK_SECRET_CACHE` non requis ; dépôts enregistrés chargés depuis configuration/seed (table).
- **Outillage** : `pyproject.toml`, dépendances gérées avec `uv` (alternative pip), Ruff (lint/format), mypy strict, Pytest + pytest-cov, `httpx`/FastAPI `TestClient`, `testcontainers[postgres]` pour les tests d'intégration PostgreSQL, `import-linter` + test AST pour les frontières. Détails : ADR-0014.

### D8 — Contrat `WorkflowRequested.v1`
Écrit dans l'outbox, jamais dispatché en M1. Champs : `eventId` (UUID), `eventType: "WorkflowRequested"`, `schemaVersion: "1"`, `occurredAt`, `idempotencyKey` (`github:issue:{repository_id}:{issue_number}`), `correlationId`, `source: "github"`, `deliveryId`, `repository {id, fullName, defaultBranch, installationId, appId?}`, `issue {id, number, title, body, authorLogin, labels, state, htmlUrl, createdAt, updatedAt, contentHash, untrusted: true}`, `activation {label, rule, policyVersion}`, `intakeId`. Aucun secret. Le futur consommateur (M2) devra créer le `WorkflowRun` de façon idempotente à partir de `idempotencyKey`/`eventId`.

### D9 — Contrat HTTP et gestion des erreurs
`POST /webhooks/github` (routeur dédié). Entrée : corps brut + en-têtes GitHub. Sorties :
- `202 Accepted` : `{"outcome": "accepted"|"duplicate"|"ignored", "intakeId"?: "..."}` pour toute livraison signée valide et bien formée (y compris rejeu/ignoré).
- `400 Bad Request` : en-têtes requis absents/malformés ou payload invalide.
- `401 Unauthorized` : signature absente, malformée ou invalide (corps générique).
- `403 Forbidden` : dépôt non enregistré/inactif ou installation/application incohérente.
- `413 Payload Too Large`, `415 Unsupported Media Type`.
- `500 Internal Server Error` : erreur transitoire/interne, transaction annulée, corps générique, erreur journalisée avec corrélation ; GitHub peut réessayer.

Messages d'erreur génériques, sans divulgation de détails internes ni du motif de signature. Le cas d'usage retourne des résultats/erreurs de domaine typés ; l'adaptateur HTTP les mappe.

### D10 — Journalisation, observabilité et audit
- Port `StructuredLogger` (adaptateur JSON stdlib) ; champs : `event`, `delivery_id`, `repository_id`, `issue_number`, `intake_id`, `outcome`, `reason_code`, `duration_ms`, `trace_id`, `correlation_id`.
- Interdits en logs : secret, signature, corps brut, titre/corps d'Issue, contenu de labels non nécessaire. Les motifs sont des codes (`invalid_signature`, `repository_not_allowed`, `activation_label_absent`, …), jamais du contenu non fiable.
- Métriques (via port télémétrie, exploitable plus tard par OTel) : compteurs par `event`, `action`, `outcome` ; histogramme de durée ; compteurs de rejets de signature et de doublons.
- Les refus de sécurité (signature invalide, dépôt non autorisé) sont des événements de log/audit corrélés. L'écriture dans le journal d'audit chaîné du module `governance` est un port optionnel à brancher ; en M1, la journalisation structurée et la table `webhook_deliveries` fournissent la trace.

### D11 — GitHub App et moindre privilège
Configuration documentée dans `docs/integrations/github-app.md` : App GitHub avec webhook secret, événement souscrit `issues` uniquement, permissions minimales `issues: read` et `metadata: read` (aucune permission d'écriture en M1), cible d'installation vérifiée. Aucun appel API sortant en M1 ; la clé privée GitHub App n'est pas requise par le module. Les dépôts autorisés sont déclarés dans `registered_repositories`.

### D12 — Stratégie de tests
- **Unitaires domaine** : politiques d'activation, normalisation `IssueSnapshot`, bornes de champs, invariants `IssueIntake`/`WebhookDelivery`, clé d'idempotence.
- **Unitaires application** (fakes en mémoire) : ordre signature→parsing, événements/actions, dépôt autorisé/interdit, installation incohérente, label absent, doublons livraison/Issue, concurrence simulée, émission outbox exactement une fois, rollback.
- **Adaptateurs** : vecteurs HMAC SHA-256 (calcul indépendant), signature absente/malformée, rotation de secret, corps UTF-8, taille max, Content-Type, validation Pydantic stricte, mapping HTTP, absence de secrets/contenu dans les logs (`caplog`).
- **Intégration PostgreSQL** (testcontainers) : migrations Alembic, contraintes uniques, transaction atomique, conflits de livraison/intake, requêtes concurrentes sur la même Issue (un seul intake/outbox), requête d'outbox.
- **Frontières architecturales** : tests d'import (domaine sans FastAPI/Pydantic/SQLAlchemy/GitHub ; application sans adaptateurs ; adaptateurs sans accès au domaine d'autres modules).
- **Contrat** : validation du schéma `WorkflowRequested.v1` et absence de secrets.
- Détail complet dans `docs/architecture/github-integration.md` et les tâches.

## Risks / Trade-offs

- **Contenu brut non conservé** → facilite la minimisation des données mais limite le débogage rejeu ; atténué par `payload_hash`, snapshot normalisé, logs de motifs. Archivage optionnel ultérieur.
- **Rejeu sans horodatage signé** → un rejeu identique est un no-op grâce à `X-GitHub-Delivery` ; pas de fenêtre temporelle cryptographique (limite de GitHub), à documenter comme risque résiduel acceptable.
- **Un seul intake par Issue** → simple et sûr pour M1, mais pas de ré-exécution après workflow terminé (OQ-15) ; extension de schéma/idempotence prévue.
- **Stack synchrone SQLAlchemy/psycopg** → simplicité et fiabilité transactionnelle, mais un handler FastAPI bloquant un thread par requête ; acceptable pour le volume initial, évolution async possible derrière les ports.
- **Pas de dispatcheur d'outbox en M1** → événements persistés sans consommateur ; un test d'intégration vérifie l'écriture, le dispatch réel arrive en M2.
- **Dépendance aux en-têtes GitHub App (`X-GitHub-Hook-Installation-Target-*`)** → certains événements/environnements peuvent ne pas les fournir ; vérifiés lorsqu'ils sont présents, identité dépôt/installation toujours vérifiée par le payload et le registre.
- **Pydantic strict sur sous-ensemble du payload** → GitHub peut ajouter des champs ; les champs inconnus sont ignorés explicitement au niveau du sous-ensemble, les champs requis/types restent stricts pour éviter les régressions silencieuses.

## Open Questions

- **OQ-15** : politique de ré-exécution d'une Issue après terminaison d'un workflow (nouveau label, réouverture, commande) — à trancher avant M2/M3 ; sans impact sur le schéma M1 au-delà de la contrainte unique à faire évoluer.
- **Configuration des dépôts** : seed par migration, fichier de configuration ou futur back-office ? M1 retient un seed/config ; l'API d'administration est hors périmètre.
- **Rétention des livraisons** (`webhook_deliveries`) et anonymisation éventuelle : à aligner sur OQ-06.
- Les questions OQ-01 à OQ-07, OQ-10 à OQ-12 et OQ-14 restent hors décision M1.

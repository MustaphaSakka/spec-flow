# Module `github_integration` — Architecture et contrats M1

Responsable de la **réception et de la préparation** des événements GitHub : authentifier le webhook, valider et normaliser une Issue activée, garantir l'idempotence et écrire un événement `WorkflowRequested` durable dans l'outbox. Ne crée aucun `WorkflowRun` en M1. Voir ADR-0012, ADR-0013, ADR-0014.

## 1. Responsabilités

**Dans le périmètre M1**
- Endpoint `POST /webhooks/github` et lecture du corps brut.
- Vérification HMAC SHA-256 de la signature (secret courant + précédent).
- Validation stricte des en-têtes et du payload `issues` (Pydantic v2 aux frontières).
- Vérification du dépôt, de l'installation et de l'application cibles.
- Politique d'activation opt-in par label.
- Normalisation de l'Issue en snapshot métier borné (contenu non fiable).
- Idempotence livraison et Issue ; persistance transactionnelle livraison + intake + outbox.
- Émission `WorkflowRequested.v1` dans l'outbox ; journalisation structurée expurgée.

**Hors périmètre M1**
- Création de `WorkflowRun`, machine à états, orchestrateur, workers de consommation de l'outbox.
- Agents, LLM, prompts, bac à sable, revue, création de PR.
- Appels sortants à l'API GitHub (la clé privée GitHub App n'est pas requise par ce module).
- API d'administration du registre de dépôts (seed/configuration uniquement).

## 2. Structure hexagonale et règles de dépendance

```mermaid
flowchart TB
    subgraph Inbound["Adaptateurs entrants"]
        HTTP["FastAPI : POST /webhooks/github\nPydantic headers/payload\ngestion du corps brut\nmapping HTTP"]
    end
    subgraph App["Application"]
        UC["ReceiveGitHubWebhook"]
        PORTS["Ports : SignatureVerifier,\nWebhookDecoder, RepositoryRegistry,\nDeliveryRepository, IntakeRepository,\nOutboxRepository, UnitOfWork, Clock,\nIdGenerator, StructuredLogger, SecretProvider"]
    end
    subgraph Domain["Domaine (Python pur)"]
        AG["IssueIntake, WebhookDelivery\nIssueSnapshot, ActivationPolicy\nRepositoryRef, DeliveryId, ..."]
    end
    subgraph Outbound["Adaptateurs sortants"]
        PG["PostgreSQL : repositories,\nUnitOfWork, outbox\n(SQLAlchemy Core + psycopg 3)"]
        HMAC["HmacSignatureVerifier\n(stdlib hmac/hashlib)"]
        LOG["StructuredLogger JSON"]
        CFG["Config / SecretProvider"]
    end

    HTTP --> UC
    UC --> AG
    UC --> PORTS
    PORTS -.-> HMAC
    PORTS -.-> PG
    PORTS -.-> LOG
    PORTS -.-> CFG
```

Règles vérifiées par tests d'architecture :
- `domain/` : aucun import de FastAPI, Pydantic, SQLAlchemy, psycopg, SDK GitHub, ni d'un autre module.
- `application/` : n'importe aucun adaptateur ; définit les ports (`Protocol`/ABC) et DTO (dataclasses).
- `adapters/` : peut importer le domaine et l'application de son module ; ne lit jamais les tables d'un autre module.
- `bootstrap/` : seul endroit qui assemble les implémentations (composition root).

Structure cible :

```
src/specflow/github_integration/
  domain/
    value_objects.py      # IDs, RepositoryRef, LabelName, PayloadHash, ...
    model.py              # WebhookDelivery, IssueIntake, IssueSnapshot, RegisteredRepository
    activation.py         # ActivationPolicy, ActivationDecision
    events.py             # WorkflowRequested (données), domaines internes
    errors.py             # erreurs de domaine typées
  application/
    use_cases/receive_github_webhook.py
    ports/inbound.py
    ports/outbound.py
    contracts/workflow_requested.py   # schéma Pydantic du contrat de sortie
  adapters/
    inbound/http/         # router FastAPI, schémas Pydantic requête/réponse, mapping erreurs
    inbound/github/       # modèles Pydantic du payload issues, décodeur, normalisateur
    outbound/security/    # HmacSignatureVerifier
    outbound/persistence/ # tables, repositories, unit_of_work, outbox
    outbound/logging/     # StructuredLogger JSON
  bootstrap/              # config (pydantic-settings), composition root, app factory
migrations/               # Alembic (schéma github_integration)
```

## 3. Modèle de domaine M1

| Élément | Type | Champs clés / règles |
|---|---|---|
| `WebhookDelivery` | Agrégat racine | `deliveryId` unique, `eventType`, `action?`, `repositoryId?`, `installationId?`, `payloadHash`, `outcome` (`ACCEPTED_FOR_WORKFLOW`, `IGNORED`, `DUPLICATE`, `REJECTED_POLICY`, `REJECTED_AUTH`), `reasonCode?`, `intakeId?`, `correlationId`, `receivedAt`, `processedAt`. Résultat terminal immuable. |
| `IssueIntake` | Agrégat racine | `id`, `repository` (`RepositoryRef`), `installationId`, `issue` (`IssueSnapshot`), `activation` (`ActivationDecision`), `idempotencyKey`, `sourceDeliveryId`, `status = ACCEPTED_FOR_WORKFLOW`, `createdAt`. Unique par `(repositoryId, issueNumber)`. |
| `IssueSnapshot` | Value object immuable | `issueId`, `number`, `title`, `body`, `authorLogin`, `labels`, `state`, `htmlUrl`, `createdAt`, `updatedAt`, `contentHash`. Champs bornés ; textes non fiables conservés tels quels comme données. |
| `ActivationPolicy` | Value object | `activationLabel` (défaut `specflow`), actions déclenchantes `{opened, labeled, reopened}`, exigence `state == open`, `policyVersion`. |
| `ActivationDecision` | Value object | `activated: bool`, `reasonCode`, `label`, `policyVersion`. |
| `RegisteredRepository` | Entité de configuration | `repositoryId`, `installationId`, `fullName`, `defaultBranch`, `activationLabel`, `active`, `policyVersion`. |
| `RepositoryRef` | Value object | `repositoryId`, `installationId`, `fullName`, `defaultBranch`. |
| `WorkflowRequested` | Événement de contrat | Voir §6.3. |

Invariants :
- **INV-GI-1** : une livraison n'est persistée qu'après vérification de signature réussie.
- **INV-GI-2** : un `deliveryId` ne produit qu'un traitement ; le résultat enregistré est terminal.
- **INV-GI-3** : un `IssueIntake` n'existe que pour une Issue ouverte d'un dépôt actif avec installation/application conformes et label d'activation présent sur une action déclenchante.
- **INV-GI-4** : au plus un `IssueIntake` par `(repositoryId, issueNumber)` ; clé d'idempotence déterministe.
- **INV-GI-5** : le contenu de l'Issue est une donnée non fiable ; il n'est jamais interprété, exécuté ou utilisé pour modifier la politique.
- **INV-GI-6** : livraison, intake et événement outbox sont écrits dans une même transaction ; un `WorkflowRequested` référence exactement un intake et il y en a au plus un par intake.
- **INV-GI-7** : le payload brut et les secrets ne sont jamais persistés.

## 4. Ports et adaptateurs

| Port | Sens | Rôle | Adaptateur M1 |
|---|---|---|---|
| `ReceiveGitHubWebhook` (inbound) | entrant | Cas d'usage unique : requête brute + en-têtes → résultat typé | Appelé par le routeur FastAPI |
| `SignatureVerifier` | sortant | Vérifier HMAC SHA-256 du corps brut (secret courant/précédent) | `HmacSignatureVerifier` (stdlib) |
| `SecretProvider` | sortant | Fournir les secrets configurés juste à temps | Environnement / futur gestionnaire de secrets |
| `GitHubWebhookDecoder` | sortant | Valider/décoder les en-têtes et le payload `issues` via Pydantic, produire un DTO typé | Décodeur Pydantic dans `adapters/inbound/github` |
| `RepositoryRegistry` | sortant | Charger `RegisteredRepository` par `repositoryId` / vérifier installation et app | PostgreSQL (`registered_repositories`) |
| `WebhookDeliveryRepository` | sortant | Réclamer/enregistrer une livraison, détecter doublon | PostgreSQL (`webhook_deliveries`) |
| `IssueIntakeRepository` | sortant | Créer/retrouver un intake, gérer conflit d'unicité | PostgreSQL (`issue_intakes`) |
| `OutboxRepository` | sortant | Ajouter `WorkflowRequested` dans la transaction courante | PostgreSQL (`outbox_events`) |
| `UnitOfWork` | sortant | Frontière transactionnelle unique, commit/rollback | Session SQLAlchemy + transaction |
| `Clock`, `IdGenerator` | sortant | Horodatage et identifiants injectables (tests déterministes) | Implémentations système / fake |
| `StructuredLogger` | sortant | Logs JSON corrélés et expurgés | Stdlib logging JSON |
| `Telemetry` | sortant | Compteurs/histogrammes (extension OTel M0) | Adaptateur no-op/M1 simple |

## 5. Flux de traitement

### 5.1 Diagramme de séquence nominal

```mermaid
sequenceDiagram
    autonumber
    participant GH as GitHub
    participant API as FastAPI adapter
    participant UC as ReceiveGitHubWebhook
    participant SIG as SignatureVerifier
    participant DEC as WebhookDecoder
    participant UOW as UnitOfWork
    participant REG as RepositoryRegistry
    participant DEL as DeliveryRepository
    participant INT as IntakeRepository
    participant OUT as OutboxRepository
    participant DB as PostgreSQL
    participant LOG as StructuredLogger

    GH->>API: POST /webhooks/github (raw body + headers)
    API->>API: Contrôle taille (413) et Content-Type JSON (415)
    API->>UC: handle(raw body, headers)
    UC->>SIG: verify(signature, raw body)
    SIG-->>UC: OK (secret courant ou précédent)
    UC->>DEC: decode(event, delivery, payload)
    DEC-->>UC: IssueWebhook (delivery, action, repo, issue)
    UC->>UOW: begin()
    UC->>DEL: claim(deliveryId, payloadHash, metadata)
    alt delivery déjà connue
        DEL-->>UC: conflit → résultat existant
        UC->>UOW: commit()
        UC->>LOG: outcome=duplicate
        UC-->>API: Accepted(result=duplicate)
        API-->>GH: 202 {outcome: duplicate, intakeId?}
    else nouvelle livraison
        DEL-->>UC: claimed
        alt événement ou action non déclenchante
            UC->>DEL: markIgnored(reason)
            UC->>UOW: commit()
            UC-->>API: Accepted(result=ignored)
            API-->>GH: 202 {outcome: ignored}
        else événement issues déclenchant
            UC->>REG: findRegistered(repositoryId, installationId, appId)
            alt dépôt absent/inactif ou installation incohérente
                UC->>DEL: markRejectedPolicy(reason)
                UC->>UOW: commit()
                UC-->>API: RejectedUnauthorized
                API-->>GH: 403
            else dépôt autorisé
                UC->>UC: évaluer ActivationPolicy (open + label)
                alt non activée
                    UC->>DEL: markIgnored(reason)
                    UC->>UOW: commit()
                    UC-->>API: Accepted(result=ignored)
                    API-->>GH: 202 {outcome: ignored}
                else activée
                    UC->>UC: normaliser IssueSnapshot + IssueIntake
                    UC->>INT: insertIfAbsent(intake)
                    alt intake already exists (course/autre livraison)
                        INT-->>UC: existing intake
                        UC->>DEL: markDuplicate(existingIntakeId)
                        UC->>UOW: commit()
                        UC-->>API: Accepted(result=duplicate)
                        API-->>GH: 202 {outcome: duplicate, intakeId}
                    else intake créé
                        INT-->>UC: created
                        UC->>OUT: append(WorkflowRequested.v1)
                        UC->>DEL: markAccepted(intakeId)
                        UC->>UOW: commit()
                        UC->>LOG: outcome=accepted + correlation
                        UC-->>API: Accepted(result=accepted, intakeId)
                        API-->>GH: 202 {outcome: accepted, intakeId}
                    end
                end
            end
        end
    end
    Note over OUT,DB: M2 — un futur worker lira outbox_events<br/>et créera le WorkflowRun de façon idempotente
```

### 5.2 Rejet de signature (avant tout parsing)

```mermaid
sequenceDiagram
    autonumber
    participant GH as GitHub
    participant API as FastAPI adapter
    participant UC as ReceiveGitHubWebhook
    participant SIG as SignatureVerifier
    participant LOG as StructuredLogger

    GH->>API: POST /webhooks/github
    API->>UC: handle(raw body, headers)
    UC->>SIG: verify(signature, raw body)
    SIG-->>UC: invalide / absent / malformé
    UC->>LOG: security event (motif générique, delivery_id, trace_id)
    UC-->>API: SignatureRejected
    API-->>GH: 401 Unauthorized (corps générique)
    Note over UC: Aucun parsing Pydantic, aucune écriture DB
```

### 5.3 Décision d'activation

```mermaid
flowchart TB
    A["Webhook vérifié et décodé"] --> B{"event == issues ?"}
    B -- non --> IGN1["IGNORED (event non-Issue)"]
    B -- oui --> C{"action ∈ opened, labeled, reopened ?"}
    C -- non --> IGN2["IGNORED (action non déclenchante)"]
    C -- oui --> D{"dépôt enregistré + actif\ninstallation et app conformes ?"}
    D -- non --> REJ["REJECTED_POLICY (403)"]
    D -- oui --> E{"issue.state == open ?"}
    E -- non --> IGN3["IGNORED (Issue fermée)"]
    E -- oui --> F{"label d'activation présent ?"}
    F -- non --> IGN4["IGNORED (label absent)"]
    F -- oui --> G{"intake déjà existant pour\n(repo, issue) ?"}
    G -- oui --> DUP["DUPLICATE (sans outbox)"]
    G -- non --> OK["ACCEPTED : intake + WorkflowRequested"]
```

## 6. Contrats

### 6.1 Contrat HTTP entrant

`POST /webhooks/github`

En-têtes requis / utilisés :

| En-tête | Usage | Si absent/invalide |
|---|---|---|
| `X-Hub-Signature-256` | Signature HMAC SHA-256 (`sha256=<hex>`) du corps brut | `401` |
| `X-GitHub-Event` | Type d'événement (`issues` attendu) | `400` |
| `X-GitHub-Delivery` | Identifiant de livraison (clé d'idempotence) | `400` |
| `X-GitHub-Hook-Installation-Target-Type` | Doit valoir `integration` s'il est présent | `400` / `403` selon politique |
| `X-GitHub-Hook-Installation-Target-ID` | Identifiant d'application cible ; comparé à `GITHUB_APP_ID` si configuré | `403` si incohérent |
| `Content-Type` | `application/json` | `415` |
| `traceparent` (optionnel) | Corrélation W3C | trace générée |

Réponses :

| Code | Situation | Corps |
|---|---|---|
| `202` | Livraison signée valide et bien formée : `accepted`, `duplicate` ou `ignored` | `{"outcome": "accepted\|duplicate\|ignored", "intakeId": "…"?, "reasonCode": "…"?}` |
| `400` | En-tête requis absent/malformé ou payload `issues` invalide | `{"error": "invalid_request"}` |
| `401` | Signature absente, malformée ou invalide | `{"error": "unauthorized"}` |
| `403` | Dépôt non enregistré/inactif, installation ou application incohérente | `{"error": "forbidden"}` |
| `413` | Corps > `WEBHOOK_MAX_BODY_BYTES` (défaut 1 Mio) | `{"error": "payload_too_large"}` |
| `415` | `Content-Type` non JSON | `{"error": "unsupported_media_type"}` |
| `500` | Erreur interne/transitoire ; transaction annulée | `{"error": "internal_error", "correlationId": "…"}` |

### 6.2 Contrat applicatif (cas d'usage)

Entrée : `RawWebhookRequest { rawBody: bytes, headers: GitHubWebhookHeaders, receivedAt }` (l'adaptateur HTTP fournit le corps brut ; l'application ne dépend pas de FastAPI).

Sortie : `ReceiveWebhookResult` typé :
- `Accepted(intakeId)` — nouvel intake et événement outbox ;
- `Duplicate(delivery, intakeId?)` — livraison déjà connue ou intake déjà existant ;
- `Ignored(reasonCode)` — événement/action/label/état non éligible ;
- erreurs : `InvalidSignature`, `MalformedWebhook`, `RepositoryNotAuthorized`, `InternalPersistenceError` (rollback effectué).

### 6.3 Événement `WorkflowRequested.v1` (outbox)

```json
{
  "eventId": "0192f3a0-7c1e-7b3a-9d2e-4f5a6b7c8d90",
  "eventType": "WorkflowRequested",
  "schemaVersion": "1",
  "occurredAt": "2026-12-17T15:04:05Z",
  "idempotencyKey": "github:issue:123456789:42",
  "correlationId": "b0c1d2e3-...",
  "intakeId": "0192f3a0-...",
  "source": "github",
  "deliveryId": "72d3162e-cc78-11e3-81ab-4c9367dc0958",
  "repository": {
    "id": 123456789,
    "fullName": "org/repo",
    "defaultBranch": "main",
    "installationId": 987654,
    "appId": 111222
  },
  "issue": {
    "id": 555666,
    "number": 42,
    "title": "…texte non fiable…",
    "body": "…texte non fiable…",
    "authorLogin": "octocat",
    "labels": ["specflow", "enhancement"],
    "state": "open",
    "htmlUrl": "https://github.com/org/repo/issues/42",
    "createdAt": "2026-12-17T14:00:00Z",
    "updatedAt": "2026-12-17T15:03:00Z",
    "contentHash": "sha256:…",
    "untrusted": true
  },
  "activation": {
    "label": "specflow",
    "rule": "label-opt-in",
    "policyVersion": "1"
  }
}
```

Règles du contrat : aucun secret ; `schemaVersion` obligatoire ; champs `issue.title`, `issue.body`, `labels` explicitement non fiables (`untrusted: true`) ; toute évolution incompatible crée une version de schéma (v2) ; le futur consommateur doit dédupliquer par `eventId` et `idempotencyKey`.

### 6.4 Tables PostgreSQL (schéma `github_integration`)

| Table | Clés / contraintes | Rôle |
|---|---|---|
| `registered_repositories` | PK `repository_id` ; unique `full_name` | Registre des dépôts autorisés (seed/config) : `installation_id`, `default_branch`, `activation_label`, `active`, `policy_version` |
| `webhook_deliveries` | PK `delivery_id` | Idempotence livraison : `event_type`, `action`, `repository_id`, `installation_id`, `payload_hash`, `outcome`, `reason_code`, `intake_id`, `received_at`, `processed_at`, `correlation_id` |
| `issue_intakes` | PK `id` ; unique `(repository_id, issue_number)` ; unique `idempotency_key` ; unique `source_delivery_id` | Intakes normalisés : `issue_snapshot` jsonb, `activation_label`, `policy_version`, `status`, `created_at` |
| `outbox_events` | PK `id` ; unique `(aggregate_type, aggregate_id, event_type)` | Événements durables : `aggregate_type='issue_intake'`, `aggregate_id=intake_id`, `event_type='WorkflowRequested'`, `schema_version`, `payload` jsonb, `occurred_at`, `published_at`, `attempts` |

Aucune colonne ne contient de payload brut, de signature ou de secret. Les données de configuration sont chargées par seed/migration en M1.

## 7. Idempotence et concurrence

| Situation | Mécanisme | Effet observé |
|---|---|---|
| Même `X-GitHub-Delivery` rejoué | Verrou consultatif transactionnel PostgreSQL par `delivery_id` (`pg_advisory_xact_lock`) + PK `webhook_deliveries.delivery_id` | `202 duplicate`, aucun nouvel effet |
| Deux livraisons simultanées identiques | Verrou consultatif transactionnel + contrainte PK | Une seule traite, l'autre renvoie `duplicate` |
| Deux livraisons déclenchantes distinctes pour la même Issue | Unique `(repository_id, issue_number)` + clé `github:issue:{repo_id}:{issue_number}` ; insertion `ON CONFLICT DO NOTHING` | Un seul intake/outbox ; l'autre `202 duplicate` |
| Course concurrente sur la même Issue | Contrainte unique PostgreSQL ; le perdant observe le conflit, relit l'intake existant et enregistre `DUPLICATE_ISSUE` | Aucun `500`, un seul `WorkflowRequested` |
| Échec outbox après intake | Transaction unique + rollback | Aucune écriture partielle, `500` |

## 8. Erreurs, journalisation, configuration

- Journalisation JSON corrélée : `event`, `delivery_id`, `repository_id`, `issue_number`, `intake_id`, `outcome`, `reason_code`, `duration_ms`, `trace_id`, `correlation_id`. Interdits : secret, signature, corps brut, titre/corps d'Issue.
- Raisons normalisées (`reason_code`) : `invalid_signature`, `malformed_payload`, `unsupported_event`, `unsupported_action`, `repository_not_allowed`, `repository_mismatch`, `installation_mismatch`, `application_mismatch`, `issue_not_open`, `activation_label_absent`, `duplicate_delivery`, `duplicate_issue`.
- Configuration (`pydantic-settings`) : `DATABASE_URL`, `GITHUB_WEBHOOK_SECRET` (obligatoire), `GITHUB_WEBHOOK_SECRET_PREVIOUS` (optionnel), `GITHUB_APP_ID` (optionnel mais comparé si présent), `WEBHOOK_MAX_BODY_BYTES` (défaut 1 048 576). Échec au démarrage si le secret courant manque. Le seed du registre est fourni par `specflow.bootstrap.seed_repositories` à partir de `GITHUB_REPOSITORIES_JSON` (upsert idempotent, sans API d'administration).
- Vérification d'intégrité des signatures avec `hmac.compare_digest` ; le secret n'apparaît jamais en clair dans les erreurs.

## 9. Stratégie de tests

| Niveau | Cible | Exemples de cas |
|---|---|---|
| Unitaires domaine | Value objects, agrégats, politique | bornes d'IDs, `IssueSnapshot` tronquage/limites, `ActivationPolicy` (chaque raison de refus), invariants intake/delivery |
| Unitaires application (fakes) | `ReceiveGitHubWebhook` | ordre signature→décodage (aucun appel si signature KO), livraison dupliquée, événement non-Issue, action `edited`, dépôt absent/inactif, installation incohérente, label absent, Issue fermée, succès, conflit d'intake, échec outbox/rollback |
| Adaptateurs sécurité | HMAC | vecteur calculé indépendamment, UTF-8/corps brut, absence, format invalide, hex court, rotation (secret précédent) |
| Adaptateurs HTTP/payload | FastAPI `TestClient`/`httpx` | codes `202/400/401/403/413/415/500`, corps génériques, `Content-Type`, taille max, en-têtes manquants, payload `issues` malformé, champs inconnus |
| Journalisation | `caplog` | présence des IDs de corrélation ; absence de secret, signature, corps, titre/corps |
| Intégration PostgreSQL | testcontainers | migrations `upgrade`/`downgrade`, contraintes uniques, atomicité livraison+intake+outbox, rollback, concurrence sur Issue (2 threads → 1 intake/1 outbox), doublon livraison, aucun `WorkflowRun` |
| Contrat | `WorkflowRequested.v1` | sérialisation, champs requis, `schemaVersion`, `untrusted`, absence de secret |
| Architecture | import-linter + AST | domaine sans FastAPI/Pydantic/SQLAlchemy/GitHub ; application sans adaptateurs ; adaptateurs sans accès croisé ; seul bootstrap importe les implémentations |

Les scénarios de `openspec/changes/m1-github-integration/specs/github-integration/spec.md` sont la référence d'acceptation. Traçabilité exigence → tests :

| Exigence | Tests principaux |
|---|---|
| Réception avec corps brut | `tests/unit/github_integration/http/test_router.py::test_valid_webhook_returns_202_accepted`, `::test_body_too_large_returns_413`, `::test_unsupported_content_type_returns_415` |
| Signature HMAC / rotation | `tests/unit/github_integration/adapters/test_hmac.py` (tous), `::test_use_case.py::test_invalid_signature_stops_before_decoder_and_persistence` |
| Validation en-têtes/payload | `tests/unit/github_integration/adapters/test_decoder.py`, `::test_router.py::test_malformed_payload_returns_400`, `::test_missing_event_or_delivery_headers_return_400` |
| Détection événements pertinents | `::test_decoder.py::test_non_issue_event_is_decoded_without_payload_parsing`, `::test_use_case.py::test_non_issue_event_is_ignored_and_persisted`, `::test_non_triggering_action_is_ignored` |
| Dépôt/installation autorisés | `::test_use_case.py::test_unauthorized_repository_or_installation_is_rejected`, `::test_app_id_mismatch_is_rejected_and_match_is_accepted`, `tests/integration/test_postgres_github_integration.py::test_unauthorized_repository_is_recorded_as_rejected_without_intake`, `::test_inactive_repository_is_rejected` |
| Activation opt-in par label | `tests/unit/github_integration/domain/test_activation.py` (tous), `::test_use_case.py::test_missing_activation_label_is_ignored`, `::test_closed_issue_is_ignored`, `::test_custom_label_repository_activation` |
| Normalisation / contenu non fiable | `tests/unit/github_integration/domain/test_value_objects.py`, `::test_decoder.py::test_unknown_fields_are_ignored_and_hostile_content_is_preserved_as_data`, `tests/integration/...::test_accepted_webhook_persists_delivery_intake_and_outbox` |
| Idempotence livraisons | `::test_use_case.py::test_duplicate_delivery_returns_same_result_without_second_effects`, `::test_replayed_ignored_delivery_returns_ignored_result`, `tests/integration/...::test_duplicate_delivery_is_idempotent`, `::test_concurrent_identical_deliveries_yield_single_record` |
| Unicité par Issue / concurrence | `::test_use_case.py::test_second_triggering_delivery_for_same_issue_is_duplicate_issue`, `tests/integration/...::test_second_delivery_for_same_issue_is_duplicate_issue`, `::test_concurrent_distinct_deliveries_for_same_issue_yield_single_intake_and_outbox` |
| Persistance transactionnelle / outbox | `::test_use_case.py::test_outbox_failure_rolls_back_and_logs_error`, `::test_commit_failure_rolls_back_and_propagates`, `tests/integration/...::test_outbox_failure_rolls_back_delivery_and_intake`, `::test_migrations_apply_downgrade_and_reapply_on_blank_database` |
| Contrat `WorkflowRequested.v1` | `tests/unit/github_integration/domain/test_workflow_requested_contract.py` (tous), `tests/integration/...::test_accepted_webhook_persists_delivery_intake_and_outbox` |
| Journalisation expurgée | `tests/unit/github_integration/adapters/test_logger.py`, `::test_use_case.py::test_real_json_logger_never_logs_secret_body_or_title`, `::test_real_json_logger_does_not_log_invalid_signature_or_body` |
| Erreurs et codes HTTP | `tests/unit/github_integration/http/test_router.py` (tous), `tests/integration/...::test_http_boundary_with_testclient_and_real_postgres` |
| Configuration / secrets | `tests/unit/bootstrap/test_config.py` (tous) |
| Frontières architecturales | `tests/architecture/test_boundaries.py`, `import-linter` (4 contrats) |

## 10. Intégration future M2

- Un worker du module `workflow` lira `outbox_events` (non publiés) puis créera le `WorkflowRun` à l'état `RECEIVED` de façon idempotente à partir de `eventId` / `idempotencyKey`, avant d'émettre les événements de workflow M0.
- La contrainte « un seul workflow actif par Issue » et la politique de ré-exécution (OQ-15) seront portées par `workflow` ; le schéma d'intake pourra évoluer par migration.
- Le dispatcheur d'outbox, la télémétrie OTel complète et l'audit chaîné `governance` seront branchés via leurs ports sans modification du domaine `github_integration`.


## 10. Implémentation MVP-5 — GitHub App sortante contrôlée

- **Configuration** : `GitHubRuntimeConfig` (`bootstrap/mvp5.py`) + `build_github_runtime_config_from_env` lisent `SPECFLOW_GITHUB_APP_ID`, `SPECFLOW_GITHUB_APP_PRIVATE_KEY` ou `SPECFLOW_GITHUB_APP_PRIVATE_KEY_PATH`, `SPECFLOW_GITHUB_API_URL` (HTTPS ; HTTP boucle locale uniquement en test), timeouts/retries/backoff/marge de rafraîchissement. Aucune clé ni jeton par défaut. Le registre `github_integration.registered_repositories` est étendu (`push_remote_url`, `pr_enabled`) et seedé depuis `RegisteredRepositoryConfig` (`github_installation_id`, `github_owner`, `github_repo`, `pr_base_branch`, `push_remote_url`, `pr_enabled`) ; un dépôt non enregistré/inactif ou `pr_enabled=false` est refusé.
- **Authentification** : `Rs256JwtSigner` (Python standard, sans dépendance cryptographique) émet un JWT App court (`iat−60s`, `exp+540s`, `iss=app_id`) ; `GitHubRestApi.issue_installation_token` demande un jeton limité au dépôt et aux permissions `metadata: read`, `contents: write`, `pull_requests: write` ; `CachingGitHubTokenProvider` le garde uniquement en mémoire et le rafraîchit avant expiration. Aucun jeton/clé dans PostgreSQL, logs, prompts, traces ou workspaces.
- **API REST** : lecture de branche (`git/ref/heads/<branche>`), recherche de PR ouvertes (`GET /pulls?state=open&head=owner:branche&base=base`) et création (`POST /pulls`). Aucun endpoint de fusion/fermeture/approbation. Erreurs normalisées (`GITHUB_AUTH_FAILED`, `GITHUB_PERMISSION_DENIED`, `GITHUB_RATE_LIMITED`, `GITHUB_API_5XX`, `GITHUB_TIMEOUT`, `GITHUB_NETWORK`, `GITHUB_PR_ALREADY_EXISTS`, `GITHUB_VALIDATION_FAILED`) ; GET/jetons retryés avec backoff/jitter et `Retry-After` ; `401/403 permissions` non rejoués ; POST de création sans retry interne aveugle.
- **Push** : `CliGitBranchPublisher` exécute `git push` sans shell, sans force, uniquement sur `specflow/<workflow-run-id>` (branches protégées/base refusées), hooks/config désactivés, credential éphémère en `http.extraHeader` d'environnement. `GitHubOutboundService` vérifie la branche de base, saute le push si la branche distante est déjà au SHA attendu, refuse une divergence (`GITHUB_REMOTE_BRANCH_DIVERGED`) et revérifie le SHA après push.
- **Idempotence PR** : table `pull_requests` (contraintes uniques `idempotency_key`, clé naturelle repo/branches/commit, numéro GitHub par dépôt) et `pull_request_events` (audit sans secret). Séquence : validation allowlist → jeton → vérification base → push si nécessaire → intention `PENDING` → recherche distante → création ou adoption → persistance `OPEN`. Un timeout/5xx après création laisse `PENDING` ; la tentative suivante retrouve la PR distante et la réconcilie sans doublon.
- **Observabilité** : spans `github.auth.token`, `github.auth.token.issue`, `github.api.request`, `github.branch.verify`, `github.branch.push`, `github.pr.ensure` ; attributs limités à dépôt/branche/commit/hash/numéro/statut/code d'erreur ; jamais jeton, clé, en-tête, corps ou titre.
- **Validation réelle** : test opt-in `tests/contract/test_github_app_real.py` skippé par défaut (`SPECFLOW_GITHUB_REAL_TESTS=1` et variables explicites, lecture seule) ; aucun appel GitHub.com ni dépôt métier n'a été exécuté dans cette phase. Configuration et sécurité détaillées : `docs/integrations/github-app.md` §7.

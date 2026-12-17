# Tasks — M1 : Intégration GitHub

## 1. Socle projet et outillage (OQ-13 / ADR-0014)

- [x] 1.1 Créer `pyproject.toml` (Python 3.12, FastAPI, Pydantic v2, pydantic-settings, SQLAlchemy 2.0, psycopg 3, Alembic, dev : pytest, pytest-asyncio, httpx, testcontainers, ruff, mypy, import-linter) et vérifier l'installation des dépendances
- [x] 1.2 Configurer Ruff, mypy strict et les commandes de test ; vérifier que lint/type-check passent sur le squelette vide
- [x] 1.3 Créer la structure de paquets `src/specflow/{shared,github_integration/{domain,application,adapters},bootstrap}` et `tests/{unit,integration,architecture}` avec un test d'import trivial qui passe
- [x] 1.4 Implémenter `bootstrap/config.py` (`pydantic-settings`) : `DATABASE_URL`, `GITHUB_WEBHOOK_SECRET`, `GITHUB_WEBHOOK_SECRET_PREVIOUS?`, `GITHUB_APP_ID?`, `WEBHOOK_MAX_BODY_BYTES` ; vérifier par tests que l'absence du secret courant fait échouer le démarrage
- [x] 1.5 Configurer Alembic pour le schéma `github_integration` et vérifier qu'une migration vide s'applique et se rétracte sur PostgreSQL de test

## 2. Domaine `github_integration`

- [x] 2.1 Implémenter les value objects (`RepositoryId`, `InstallationId`, `IssueNumber`, `DeliveryId`, `LabelName`, `RepositoryRef`, `PayloadHash`) et leurs bornes/validations ; vérifier par tests unitaires cas valides, cas invalides et bornes
- [x] 2.2 Implémenter `IssueSnapshot`, `ActivationPolicy`, `ActivationDecision` et `RegisteredRepository` en Python pur ; vérifier par tests unitaires (défauts, label configurable, données non interprétées)
- [x] 2.3 Implémenter les règles d'activation (`open`, actions `opened|labeled|reopened`, label présent, dépôt actif, installation/application conforme) ; vérifier par table de tests paramétrés couvrant chaque refus
- [x] 2.4 Implémenter l'agrégat `IssueIntake` (clé d'idempotence déterministe, statut, invariants) et l'agrégat `WebhookDelivery` (résultats terminaux, hash payload) ; vérifier par tests d'invariants et d'unicité
- [x] 2.5 Implémenter l'événement `WorkflowRequested` v1 et son schéma de contrat sans secret ; vérifier par test de sérialisation/désérialisation et validation du schéma
- [x] 2.6 Vérifier qu'aucun import de `domain/` ne référence FastAPI, Pydantic, SQLAlchemy ou un SDK GitHub (test d'architecture + import-linter)

## 3. Application et ports

- [x] 3.1 Définir les ports entrants/sortants (`SignatureVerifier`, `WebhookDecoder`, `RepositoryRegistry`, `WebhookDeliveryRepository`, `IssueIntakeRepository`, `OutboxRepository`, `UnitOfWork`, `Clock`, `IdGenerator`, `StructuredLogger`, `SecretProvider`) et leurs DTO ; vérifier compilation/typage strict et fakes de test
- [x] 3.2 Implémenter le cas d'usage `ReceiveGitHubWebhook` : signature → décodage → transaction → idempotence livraison → filtre événement/action → dépôt/installation → activation → normalisation → intake + outbox ; vérifier par tests unitaires avec fakes pour chaque branche
- [x] 3.3 Gérer les conflits et doublons dans le cas d'usage (livraison existante, intake existant, course concurrente) et vérifier qu'aucun événement outbox n'est émis deux fois
- [x] 3.4 Vérifier l'ordre de sécurité par test espion : aucun appel au décodage ni à la persistance si la signature échoue
- [x] 3.5 Vérifier le rollback en cas d'échec d'écriture outbox (fake UoW + test d'intégration prévu section 4)

## 4. Persistance PostgreSQL et outbox

- [x] 4.1 Créer la migration Alembic initiale : `registered_repositories`, `webhook_deliveries`, `issue_intakes`, `outbox_events` avec clés, contraintes uniques (`delivery_id`, `(repository_id, issue_number)`, `idempotency_key`, outbox unique par intake), index et types ; vérifier `upgrade`/`downgrade` sur PostgreSQL de test
- [x] 4.2 Implémenter les tables SQLAlchemy 2.0 Core et les mapping domain ↔ lignes ; vérifier par tests de round-trip sur les types (UUID, JSONB, timestamps)
- [x] 4.3 Implémenter les repositories et l'`UnitOfWork` (session/transaction unique, `commit`/`rollback`) ; vérifier par test d'intégration que livraison + intake + outbox sont atomiques
- [x] 4.4 Implémenter la réclamation de livraison (insertion unique) et la détection de doublon ; vérifier par tests d'intégration doublon séquentiel et conflit de contrainte
- [x] 4.5 Implémenter la création d'intake avec contrainte unique `(repository_id, issue_number)` et la gestion de conflit propre ; vérifier par test d'intégration deux livraisons concurrentes (threads) donnant un seul intake et une seule ligne outbox
- [x] 4.6 Vérifier que le payload brut et les secrets ne sont jamais persistés (colonnes/absence de champs) et que le hash de payload est enregistré

## 5. Adaptateur HTTP, sécurité et journalisation

- [x] 5.1 Implémenter `HmacSignatureVerifier` (stdlib `hmac`/`hashlib`, en-tête `sha256=<hex>`, comparaison à temps constant, secret courant + précédent) ; vérifier par vecteurs de test et cas absents/malformés/rotation
- [x] 5.2 Implémenter les modèles Pydantic stricts des en-têtes et du sous-ensemble payload `issues` et le décodeur `GitHubWebhookDecoder` (normalisation en objets de domaine) ; vérifier par tests payload valide, malformé, champs inconnus, bornes de taille
- [x] 5.3 Implémenter le routeur FastAPI `POST /webhooks/github` : lecture du corps brut, limite de taille (`413`), `Content-Type` (`415`), en-têtes, appel du cas d'usage, mapping des résultats et erreurs (`202`, `400`, `401`, `403`, `413`, `415`, `500`), corps génériques ; vérifier par tests HTTP avec `TestClient`/`httpx`
- [x] 5.4 Implémenter le registre PostgreSQL des dépôts (`RepositoryRegistry`) et son chargement/seed de configuration ; vérifier par tests dépôt enregistré actif, absent, inactif, installation incohérente, application cible incohérente
- [x] 5.5 Implémenter le logger structuré JSON avec corrélation et expurgation ; vérifier par `caplog` qu'aucun secret, signature, corps brut ou contenu d'Issue n'apparaît et que les champs de corrélation sont présents
- [x] 5.6 Implémenter le composition root et la fabrique FastAPI (dépendances injectées, fermeture de session, gestion des erreurs non gérées) ; vérifier le démarrage refusé si le secret est absent

## 6. Intégration, frontières et documentation

- [x] 6.1 Écrire la suite de tests d'intégration PostgreSQL (testcontainers) : migrations, transaction atomique, doublons livraison/Issue, concurrence, outbox, absence de création de `WorkflowRun`; vérifier que la suite passe localement et en CI
- [x] 6.2 Écrire les tests d'architecture (import-linter + test AST) : domaine sans FastAPI/Pydantic/SQLAlchemy/GitHub, application sans adaptateurs, absence d'accès croisé entre modules ; vérifier que la suite échoue si une règle est violée
- [x] 6.3 Ajouter un test de contrat du payload `WorkflowRequested.v1` (champs obligatoires, version, absence de secret, marquage contenu non fiable) ; vérifier qu'une modification incompatible fait échouer le test
- [x] 6.4 Vérifier les scénarios de `specs/github-integration/spec.md` par une table de traçabilité exigence → tests ; vérifier que chaque scénario est couvert
- [x] 6.5 Mettre à jour la documentation si l'implémentation diverge des contrats (docs/architecture/github-integration.md, docs/integrations/github-app.md) et vérifier les liens
- [x] 6.6 Exécuter `pytest`, `ruff check`, `mypy` et `openspec validate m1-github-integration --strict` ; consigner les résultats

## Workflow follow-up

- Après revue et validation de l'implémentation : archiver `m1-github-integration` et vérifier la mise à jour de `openspec/specs/github-integration/spec.md`.
- Préparer M2 (consommation de l'outbox par le module `workflow` et création du `WorkflowRun`).

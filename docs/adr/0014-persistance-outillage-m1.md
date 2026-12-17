# ADR-0014 — Persistance et outillage M1 : SQLAlchemy Core, psycopg 3, Alembic, Pytest

- **Statut** : Accepté (M1)
- **Date** : 2026-12-17
- **Arbitre** : OQ-13 (M0)

## Contexte

M1 introduit la première persistance PostgreSQL et la première API FastAPI. Le choix doit rester cohérent avec le monolithe modulaire hexagonal (domaine pur, adaptateurs isolés), faciliter les transactions atomiques (livraison + intake + outbox), les migrations versionnées par module et des tests fiables — sans complexité disproportionnée pour un premier module I/O léger.

## Décision

- **Accès base** : SQLAlchemy 2.0 **Core** (construction explicite des requêtes et tables) + **psycopg 3** en mode synchrone + **Alembic** pour les migrations versionnées (schéma `github_integration`, migration initiale M1).
- **Mapping** : manuel entre lignes et objets de domaine dans les repositories ; aucune entité ORM du domaine, aucun décorateur SQLAlchemy dans `domain/`.
- **Transactions** : `UnitOfWork` applicatif ouvrant une session/transaction unique pour le cas d'usage ; `commit`/`rollback` explicites.
- **API** : FastAPI avec routeur synchrone pour M1 (exécution dans le threadpool) ; contrats Pydantic v2 aux frontières uniquement ; configuration `pydantic-settings`.
- **Tests et qualité** :
  - `pytest` + `pytest-cov`, `httpx`/FastAPI `TestClient` pour l'HTTP ;
  - `testcontainers[postgres]` pour les tests d'intégration PostgreSQL (migrations, contraintes, transactions, concurrence) ;
  - `ruff` (lint/format), `mypy` strict ;
  - `import-linter` + un test AST pytest pour les frontières architecturales.
- **Dépendances** : `pyproject.toml` comme source unique ; gestion avec `uv` recommandée (verrou `uv.lock`), `pip` acceptable en environnement contraint.

## Alternatives considérées

1. **SQLAlchemy 2.0 asynchrone + asyncpg** : performant pour des I/O massifs, mais impose une pile async de bout en bout (tests, transactions, sessions) pour un module dont la seule I/O est PostgreSQL. Synchrone retenu pour la simplicité ; l'async reste possible derrière les ports si le besoin apparaît.
2. **ORM SQLAlchemy déclaratif comme modèle de domaine** : rapide à écrire mais couple le domaine à SQLAlchemy et complique les invariants purs. Écarté.
3. **SQL brut + psycopg sans SQLAlchemy** : très explicite, mais gère soi-même connexions, pooling, construction de requêtes et outillage de migration. SQLAlchemy Core apporte la structure sans ORM.
4. **Door/ autre ORM Django** : hors stack FastAPI et lourd pour un module. Écarté.
5. **Docker Compose manuel pour les tests d'intégration** : simple mais moins reproductible en CI ; `testcontainers` gère le cycle de vie PostgreSQL. Compose peut rester pour le développement local.
6. **Alembic par module vs migrations centralisées** : Alembic avec un répertoire de versions partagé mais des révisions appartenant au schéma du module ; règle documentée pour éviter les conflits.

## Conséquences

**Positives**
- Transactions et contraintes vérifiables sur un vrai PostgreSQL ; cohérence avec « PostgreSQL source de vérité ».
- Domaine et application restent indépendants de SQLAlchemy/psycopg et testables sans base.
- Migrations versionnées et testées ; outillage standard, connu et CI-compatible.

**Négatives / risques**
- Un thread par requête webhook pendant l'appel base (acceptable au volume initial ; limite mesurable).
- Mapping manuel plus verbeux qu'un ORM.
- Les tests d'intégration nécessitent Docker en local et en CI (prérequis documenté).
- `uv` peut ne pas être disponible dans certains environnements : `pyproject.toml` reste compatible pip.

## Références

- [`docs/architecture/github-integration.md`](../architecture/github-integration.md)
- [`docs/architecture/open-questions.md`](../architecture/open-questions.md) (OQ-13)
- [`ADR-0001`](0001-modular-monolith-hexagonal.md)

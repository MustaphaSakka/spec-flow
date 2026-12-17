# ADR-0001 — Monolithe modulaire en architecture hexagonale

- **Statut** : Accepté (M0)
- **Date** : 2026-12-17

## Contexte

SpecFlow orchestre un cycle de développement complet avec des agents, des validations humaines, une base de données et plusieurs systèmes externes (GitHub, LLM, sandbox, télémétrie). L'équipe est petite et le produit est en phase de cadrage : la vélocité, la clarté des frontières et la facilité d'exploitation priment sur une scalabilité organisationnelle hypothétique. Il faut néanmoins éviter le « big ball of mud » et garder la possibilité de remplacer des fournisseurs ou d'extraire des modules.

## Décision

Adopter un **monolithe modulaire** en **architecture hexagonale (ports/adaptateurs)** :

- Un seul artefact applicatif (Python 3.12), déployé en deux rôles : API d'entrée (FastAPI) et worker (orchestration + runtime d'agents).
- Modules alignés sur les bounded contexts : `workflow`, `agent_execution`, `specification`, `human_approval`, `code_repository`, `quality_review`, plus `governance` et `observability`.
- Domaine pur au centre ; cas d'application définissant des ports ; adaptateurs entrants/sortants en périphérie ; composition root unique.
- Chaque module possède son schéma PostgreSQL et communique via des ports publiés ou événements ; aucune lecture croisée des tables.

## Alternatives considérées

1. **Microservices par bounded context** (orchestrateur, service agents, service artefacts, service approbations…). Écartée : complexité opérationnelle, transactions distribuées, latence, observabilité et déploiement disproportionnés pour le volume et l'équipe ; les frontières sont déjà protégées par les modules.
2. **Monolithe « classique » en couches** (controllers → services → repositories). Écartée : couplage fort au framework et à la base, domaine noyé dans l'infrastructure, difficile à tester et à faire évoluer.
3. **Architecture événementielle pure** (services sans état partagé, chorégraphie). Écartée en v0 : la coordination d'un cycle avec approbations humaines gagne à un orchestrateur central testable ; les événements restent utilisés pour la diffusion.

## Conséquences

**Positives**
- Un seul déploiement, une seule base : exploitation et débogage simples.
- Le domaine est testable sans infrastructure ; les fournisseurs sont remplaçables via ports.
- Extraction ultérieure d'un module possible sans réécrire le domaine.

**Négatives / risques**
- Le cloisonnement doit être **activement vérifié** (tests d'architecture, revue) sinon le monolithe dérive en code spaghetti.
- Couplage au cycle de release unique.
- Les frontières de schémas et l'absence de requêtes croisées exigent de la discipline.

## Références

- [`docs/architecture/overview.md`](../architecture/overview.md)
- [`docs/domain/bounded-contexts.md`](../domain/bounded-contexts.md)
- [`ADR-0003`](0003-postgresql-outbox.md)

# ADR-0010 — État courant + log d'événements, sans event sourcing complet

- **Statut** : Accepté (M0)
- **Date** : 2026-12-17

## Contexte

Le workflow doit être durable, auditable et reprenable. Deux styles de persistance sont envisageables : stocker l'état courant et l'historique simple, ou adopter l'event sourcing complet (les événements sont la seule source de vérité et l'état est une projection). L'event sourcing apporte audit/rejeu, mais impose des projections, un versionnement rigoureux des événements, une reconstruction systématique et une complexité d'outillage. Pour ce système, l'essentiel est de pouvoir reprendre une exécution et d'en auditer les étapes.

## Décision

- **Stockage de l'état courant** dans `workflow_runs` (état, version optimiste, compteurs, budget, références d'artefacts) comme source de vérité opérationnelle.
- **Log d'événements métier** append-only (`workflow_events`) écrit dans la même transaction que chaque transition, avec numéro de séquence par workflow, type, schéma versionné, payload, causalité.
- **Outbox** transactionnel pour la publication fiable (ADR-0003) ; déduplication des consommateurs.
- Pas de projection ni de reconstruction d'état à partir des événements pour piloter le workflow ; le log sert l'historique, l'audit, le débogage et l'analyse.
- Les événements sont versionnés (`schema_version`) ; un changement de format incompatible crée une nouvelle version d'événement.

## Alternatives considérées

1. **Event sourcing complet** : audit maximal et rejeu, mais complexité de projection, migrations d'événements, lecture d'état et concurrence optimiste plus élaborées ; disproportionné pour M0 et l'équipe.
2. **État seul sans log** : simple, mais auditabilité et diagnostic faibles ; l'historique des transitions serait perdu ou reconstitué approximativement.
3. **State machine stockée en JSON opaque** : facile à faire évoluer, mais invariants moins explicites et requêtes/audit plus difficiles.

## Conséquences

**Positives**
- Simplicité opérationnelle et lisibilité de l'état ; transitions testables directement.
- Historique complet et auditables grâce au log transactionnel.
- Possibilité d'évoluer vers davantage d'événements/projections sur des sous-domaines si le besoin apparaît.

**Négatives / risques**
- Duplication contrôlée état / log : les deux doivent être écrits dans la même transaction et cohérents.
- L'audit n'est pas la source de vérité ; un écart accidentel ne serait pas automatiquement réparé par replay.
- Les évolutions de modèle nécessitent des migrations d'état (plus classiques mais à gérer).

## Références

- [`docs/workflows/execution-and-recovery.md`](../workflows/execution-and-recovery.md)
- [`ADR-0003`](0003-postgresql-outbox.md)

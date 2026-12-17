# ADR-0003 — PostgreSQL source de vérité et outbox transactionnel, sans broker en v0

- **Statut** : Accepté (M0)
- **Date** : 2026-12-17

## Contexte

L'orchestrateur doit persister durablement les états, événements, commandes idempotentes et tâches planifiées, résister aux crashs, gérer la concurrence entre workers et publier des événements de façon fiable. Le volume attendu en v0 est modéré. Ajouter un broker de messages (Kafka, RabbitMQ, SQS) augmentrait l'infrastructure à exploiter et la complexité transactionnelle sans bénéfice démontré.

## Décision

- **PostgreSQL** est la source de vérité : un schéma par module, état et événements stockés durablement.
- **Outbox transactionnel** : chaque transition écrit `workflow_runs`, `workflow_events` et `outbox_events` dans une même transaction. Un dispatcher publie les événements non publiés au moins une fois.
- **Concurrence sans broker** : les workers réclament les étapes planifiées avec des baux (`step_leases`, expiration + heartbeat) et `SELECT ... FOR UPDATE SKIP LOCKED` ; verrou optimiste par `version` de `WorkflowRun`.
- **Idempotence des consommateurs** : table `processed_events` / clés uniques.
- **Port `EventPublisher`** : l'implémentation v0 est en base (outbox) ; un bus externe pourra être ajouté plus tard sans modifier le domaine.
- **Pas d'event sourcing complet** : l'état courant est la source opérationnelle, le log d'événements fournit l'historique (voir ADR-0010).

## Alternatives considérées

1. **Kafka/RabbitMQ/SQS dès v0** : meilleure scalabilité et découplage à terme, mais infrastructure supplémentaire, livraison et ordre à gérer, outillage de débogage lourd pour un volume faible. Ajourné.
2. **Redis/queue en mémoire** : perte de durabilité, pas de transaction avec l'état relationnel. Écarté.
3. **Scheduler en mémoire (threads, APScheduler)** : état volatile, reprise difficile après crash, fort couplage au processus. Écarté.
4. **Event sourcing complet sur PostgreSQL** : audit et rejeu puissants, mais complexité de projection, versionnement d'événements, courbe d'apprentissage ; surdimensionné pour M0.

## Conséquences

**Positives**
- Une seule dépendance de stockage à opérer, sauvegarder et superviser.
- Cohérence état/événements garantie par la transaction ; reprise après crash simple.
- Ajout ultérieur d'un broker possible via le port de publication.

**Négatives / risques**
- Le polling PostgreSQL introduit une latence (configurable) et met la base au chemin critique de chaque étape ; à surveiller en charge.
- Piloter un grand nombre de consommateurs ou un très haut débit nécessitera une extraction vers un bus.
- La gestion des baux (expiration, heartbeat) doit être rigoureuse pour éviter doubles exécutions ou blocages.

## Références

- [`docs/workflows/execution-and-recovery.md`](../workflows/execution-and-recovery.md)
- [`ADR-0010`](0010-etat-log-evenements.md)

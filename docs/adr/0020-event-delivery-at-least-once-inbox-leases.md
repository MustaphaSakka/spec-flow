# ADR-0020 — Consommation fiable des outbox : at-least-once, inbox transactionnelle, leases et DLQ

- **Statut** : Accepté (M3 cadrage)
- **Date** : 2026-12-17

## Contexte

M1 et M2 écrivent leurs événements dans des tables `outbox_events` propres à leur schéma, dans la transaction métier, mais aucun dispatcheur n'existe. Les mécanismes ne sont pas identiques : M1 n'a qu'une table d'outbox et des payloads camelCase (`correlationId`, `idempotencyKey`) ; M2 a aussi un journal `sdd_events` et des payloads snake_case sans corrélation explicite dans plusieurs événements. Il faut une stratégie commune PostgreSQL-only, sans broker et sans modifier fonctionnellement M1/M2, qui résiste aux crashs, aux doublons et aux traitements concurrents.

## Décision

- **Garantie at-least-once**, jamais exactly-once ; idempotence des effets métier garantie par contraintes uniques, clés d'idempotence et transitions conditionnelles.
- **Module support `event_delivery`** (schéma `eventing`) :
  - enveloppe normalisée `EventEnvelope.v1` produite par des adaptateurs `OutboxSourcePort` propres à chaque producteur (M1 lit `github_integration.outbox_events`, M2 lit uniquement `specification.outbox_events`) ;
  - **transaction de remise** : dans une seule transaction PostgreSQL (connexion partagée par adaptateurs, aucun commit autonome du producteur), insertion idempotente dans `eventing.inbox_messages` pour chaque consommateur abonné et marquage `published_at` de l'outbox producteur ; crash avant commit → aucune écriture partielle, crash après commit → inbox et `published_at` visibles ensemble ;
  - **inbox centrale** unique par `(consumer_name, source_module, source_event_id)` avec statut, tentatives, échéance, lease ; accès via `InboxPort` uniquement ;
  - **transaction de traitement** : effets métier du consommateur + événements de sortie + passage `PROCESSED` conditionné au lease dans une même transaction PostgreSQL ;
  - **leases avec fencing** (`FOR UPDATE SKIP LOCKED`, `lease_epoch` monotone, propriétaire, échéance, heartbeat, vérification conditionnelle en dernière instruction avant commit ; échec → rollback métier/outbox/inbox), retry exponentiel avec jitter, classification transitoire/permanent, **Dead Letter Queue** isolée, rejeu opérateur idempotent/audité ;
  - **recovery** par sweeper au démarrage/périodique et **reconciliation** (outbox non publiée, inbox bloquée, leases expirés, DLQ, incohérences) avec alertes.
- Les payloads, tables et contrats M1/M2 ne sont pas modifiés ; les différences sont absorbées par les adaptateurs et une règle de corrélation/résolution documentée.

## Alternatives considérées

1. **Exactly-once / broker transactionnel** : impossible de garantir exactly-once de bout en bout avec des effets externes et PostgreSQL seul ; complexité disproportionnée. Rejeté.
2. **Broker externe (Kafka/SQS) dès M3** : ajoute un composant critiqué par ADR-0003 ; la livraison at-least-once + inbox suffit au monolithe modulaire.
3. **Inbox dupliquée dans chaque schéma consommateur** : isolation maximale mais duplication des tables/algorithmes ; l'inbox centrale associée à `InboxPort` et une transaction coordonnée par le composition root conserve la mutualisation sans SQL croisé.
4. **Lecture directe des tables d'outbox par les consommateurs** : viole les frontières de modules ; écarté au profit des adaptateurs producteurs.
5. **Lire `sdd_events` M2 comme source** : double source incohérente ; `sdd_events` reste un journal d'audit, l'outbox est l'unique source de livraison.

## Conséquences

**Positives** : aucune perte en cas de crash, reprise automatique sans état mémoire, doublons absorbés, isolation des événements toxiques, M1/M2 inchangés, observabilité du lag et des échecs.

**Négatives / risques** : transactions inter-schémas coordonnées à documenter et tester ; latence de polling ; croissance de l'inbox/DLQ à gérer par des décisions de rétention obligatoires (OQ-06, aucune purge avant arbitrage) ; les événements M2 sans corrélation nécessitent une résolution applicative mise en cache ; pas de livraison ordonnée globale (seulement par agrégat/événement si nécessaire).

## Références

- [`docs/architecture/event-delivery.md`](../architecture/event-delivery.md)
- [`ADR-0003`](0003-postgresql-outbox.md), [`ADR-0010`](0010-etat-log-evenements.md), [`ADR-0012`](0012-ingestion-github-webhooks-outbox.md), [`ADR-0015`](0015-format-canonique-json-content-addressable.md)

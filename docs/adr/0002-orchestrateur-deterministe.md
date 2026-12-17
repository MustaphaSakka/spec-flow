# ADR-0002 — Orchestrateur déterministe propriétaire de l'état

- **Statut** : Accepté (M0)
- **Date** : 2026-12-17

## Contexte

Un cycle Issue → Pull Request comporte des étapes ordonnées, des boucles de correction bornées, des suspensions pour validation humaine, des reprises et des échecs. Confier l'enchaînement à des agents autonomes (choix de la prochaine étape, appels directs entre agents) rendrait le comportement non déterministe, difficile à auditer, coûteux et impossible à sécuriser.

## Décision

Le module `workflow` est l'**unique propriétaire de l'état et des transitions**. Les agents sont des exécutants bornés :

- L'orchestrateur décide **quoi** exécuter et **quand**, applique une table de transitions explicite, gère les portes, budgets, tentatives et reprises.
- Les agents reçoivent un contexte explicite, produisent une sortie structurée validée, ne communiquent jamais directement entre eux et ne modifient jamais l'état.
- Toute interaction passe par des ports (`AgentInvoker`, `ApprovalGateway`, `RepositoryGateway`, `QualityGateway`, `PolicyEvaluator`).
- Les commandes humaines et les événements sont des entrées de l'orchestrateur ; une sortie d'agent ne peut pas déclencher une transition par elle-même.

## Alternatives considérées

1. **Orchestration par un framework de graphes d'agents** (LangGraph, CrewAI, AutoGen) : pratique pour des prototypes, mais impose son modèle d'état, rend les invariants et la reprise dépendants du framework, et favorise l'autonomie des agents. Réévaluable pour l'implémentation d'un agent, pas pour le contrôle du workflow.
2. **Chorégraphie événementielle** : chaque agent réagit à l'événement du précédent. Écartée : la logique d'orchestration se disperse, les conditions d'arrêt, budgets et portes deviennent difficiles à garantir globalement, les boucles sont moins maîtrisables.
3. **Agents autonomes avec outils d'écriture libres** : rejetée pour des raisons de sécurité et de traçabilité.

## Conséquences

**Positives**
- Comportement prévisible, testable et auditable ; reprise et idempotence centralisées.
- Frontière claire des responsabilités ; les agents peuvent évoluer sans changer le déroulement.
- Les garde-fous (budgets, portes, policies) sont appliqués en un seul endroit coordinateur.

**Négatives / risques**
- Une partie du « raisonnement » est figée dans la machine à états ; l'ajout d'une étape demande une évolution explicite (proposition OpenSpec + ADR si structurant).
- Les agents doivent s'adapter à des contrats d'entrée/sortie stricts (moins de liberté créative).
- L'orchestrateur devient un composant critique : sa fiabilité (persistance, reprise) est essentielle → ADR-0003.

## Références

- [`docs/workflows/state-machine.md`](../workflows/state-machine.md)
- [`docs/architecture/agents.md`](../architecture/agents.md)
- [`ADR-0010`](0010-etat-log-evenements.md)

# ADR-0023 — Découpage de M3 en deux incréments livrables (M3.1 / M3.2)

- **Statut** : Accepté (M3 cadrage)
- **Date** : 2026-12-17

## Contexte

M3 couvre Event Delivery, Workflow Orchestrator et Human Approval. Ces trois ensembles partagent des contrats mais ont des dépendances et des risques différents : l'infrastructure de consommation fiable conditionne l'orchestrateur et les ponts d'approbation ; Human Approval dépend de choix ouverts (OQ-04 fournisseur d'identité, OQ-05 seuils/politiques) et d'adaptations de bordure vers M2. Livrer un seul bloc monolithique augmenterait le risque de retard et de couplage des tests.

## Décision

Conserver **un seul changement OpenSpec M3** (`m3-workflow-orchestration-human-approval`) et livrer l'implémentation en **deux incréments** :

- **M3.1 — Event Delivery + Workflow Orchestrator** : schéma `eventing` (relais, inbox, leases, retry, DLQ, recovery, reconciliation, observabilité), module `workflow` (intake `WorkflowRequested.v1`, `WorkflowRun`/étapes/leases/timeouts/retries/reprise, machine à états, réactions aux événements M2/approbation via ports/fakes, commandes cancel/rerun/escalade, outbox, audit). Aucun agent/LLM/PR ; `StepExecutorPort` exercé par stubs déterministes.
- **M3.2 — Human Approval + intégration** : module `human_approval`, politiques/identité par ports, expiration/révocation, événements, adaptateur `ApprovalGateway`, pont SDD, gates workflow, tests de bout en bout.

M3.1 est entièrement testable sans Human Approval réel (moteur M2 réel + `InMemoryApprovalGateway`, `StepExecutor` stub, événements `Approval*` synthétiques via l'inbox de test). M3.2 n'altère pas les responsabilités des contextes ; il dépend explicitement de la livraison d'ADR-0024 (`ExpireApprovalBinding`, extension additive M2 acceptée comme exception autorisée) et de ses tests de non-régression, ainsi que d'OQ-04/OQ-05. M3.1 ne dépend ni n'importe le module `human_approval` réel. Critères de passage : M3.1 validé et testé (y compris scénarios de panne 1–10) avant démarrage de M3.2 ; le changement n'est archivé qu'après achèvement et revue des deux incréments.

## Alternatives considérées

1. **Un seul incrément M3** : plus simple à planifier, mais gros lot, dépendances identité/politiques bloquant aussi l'orchestrateur, tests de panne et d'intégration mêlés ; rejeté.
2. **Deux changements OpenSpec séparés (M3 et M4)** : isole davantage les revues mais fragmente des contrats partagés et complique le suivi des exigences M3 ; rejeté au profit de deux incréments dans un même changement.
3. **Human Approval d'abord** : utile pour le SDD, mais le moteur SDD n'a pas besoin d'un orchestrateur pour être testé avec un gateway fake ; l'orchestrateur et l'infrastructure de fiabilité sont le chemin critique vers M4 ; reporté en M3.2.
4. **Reporter Human Approval à un milestone séparé** : laisserait le port `ApprovalGateway` sans implémentation réelle et les workflows bloqués aux portes humaines ; rejeté.

## Conséquences

**Positives** : réduction du risque, validation intermédiaire de la fiabilité événementielle, parallélisation possible de certaines tâches M3.2, critères d'acceptation clairs par incrément.

**Négatives / risques** : deux phases de revue et de déploiement ; M3.1 doit utiliser des fakes pour les approbations (risque d'écart avec l'intégration réelle à couvrir en M3.2) ; nécessite de maintenir la cohérence des contrats entre les deux incréments.

## Références

- [`openspec/changes/m3-workflow-orchestration-human-approval/design.md`](../../openspec/changes/m3-workflow-orchestration-human-approval/design.md)
- [`docs/roadmap.md`](../roadmap.md)

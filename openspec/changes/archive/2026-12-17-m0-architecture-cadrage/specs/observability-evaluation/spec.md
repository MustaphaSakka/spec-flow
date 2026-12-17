# Spec Delta — Observability Evaluation

## Purpose

Rendre chaque exécution de SpecFlow traçable, mesurable et améliorable : tracing de bout en bout, métriques opérationnelles et de coût, logs corrélés, versionnement des prompts et évaluation continue des agents.

## ADDED Requirements

### Requirement: Tracing de bout en bout
Chaque exécution SHALL être traçable au moyen de traces distribuées corrélant un workflow, ses étapes, ses invocations d'agents, ses appels LLM et ses appels d'outils, au format compatible OpenTelemetry.

#### Scenario: Trace d'un workflow complet
- **WHEN** un workflow se déroule de la réception de l'Issue à la création de la PR
- **THEN** une trace unique relie chaque transition, invocation d'agent, appel LLM et appel d'outil avec les identifiants de corrélation

#### Scenario: Trace d'une invocation échouée
- **WHEN** une invocation d'agent échoue
- **THEN** le span en échec contient le type d'erreur, la tentative et le lien vers la trace du workflow

### Requirement: Métriques opérationnelles et de coût
Le système SHALL exposer des métriques de latence, de taux de succès, de nombre de tentatives, de tokens consommés et de coût par workflow, étape, agent et modèle, ainsi que le temps d'attente des approbations humaines.

#### Scenario: Coût détaillé d'un workflow
- **WHEN** un workflow se termine
- **THEN** le coût total et sa répartition par étape, agent et modèle sont disponibles et rattachés au workflow

### Requirement: Logs structurés corrélés et expurgés
Les logs SHALL être structurés et porter les identifiants de corrélation (workflow, étape, invocation) ; ils MUST être expurgés des secrets et des données personnelles ou sensibles selon la politique de classification.

#### Scenario: Log d'un appel d'outil
- **WHEN** un outil est appelé
- **THEN** le log contient l'identifiant d'invocation, le nom d'outil, le résultat et la durée, sans contenu secret

### Requirement: Versionnement des prompts et des modèles
Chaque prompt SHALL être versionné et immuable, et chaque invocation MUST référencer la version exacte du prompt et le modèle utilisés ; toute modification de prompt ou de modèle MUST être identifiable et traçable jusqu'aux sorties produites.

#### Scenario: Régression après modification de prompt
- **WHEN** une nouvelle version de prompt est déployée pour un agent
- **THEN** les invocations indiquent la nouvelle version et permettent de comparer les résultats aux invocations de la version précédente

### Requirement: Évaluation des agents
Le système SHALL permettre l'évaluation des agents sur des jeux de cas de référence avec des métriques définies par agent, et MUST exploiter des signaux en ligne (échecs de tests, constats de revue, rejets d'approbation, reprises humaines) pour suivre la qualité en production.

#### Scenario: Évaluation avant changement de modèle
- **WHEN** un changement de modèle est envisagé pour un agent
- **THEN** les résultats de l'agent sur le jeu de référence sont comparés à la version en production avant décision de déploiement

#### Scenario: Signal en ligne
- **WHEN** un workflow nécessite une reprise humaine après rejet d'un artefact
- **THEN** ce rejet est comptabilisé comme signal de qualité pour l'agent producteur concerné

### Requirement: Attribution et alerte de budget
Le système SHALL attribuer chaque coût à l'identifiant de workflow, d'étape, d'agent et de modèle, et MUST émettre une alerte lorsqu'un seuil de budget ou de latence configuré est franchi.

#### Scenario: Seuil de coût franchi
- **WHEN** le coût cumulé d'un workflow dépasse le seuil d'alerte configuré
- **THEN** une alerte est émise avec le détail de la répartition et l'orchestrateur en est informé

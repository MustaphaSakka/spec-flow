# ADR-0009 — Observabilité OpenTelemetry avec Langfuse derrière un port

- **Statut** : Accepté (M0)
- **Date** : 2026-12-17

## Contexte

SpecFlow doit tracer chaque workflow, étape, invocation d'agent, appel LLM et appel d'outil, mesurer coûts/latence et permettre l'évaluation continue. Plusieurs solutions coexistent : standards ouverts (OpenTelemetry) pour l'infrastructure, plateformes spécialisées LLM (Langfuse) pour les prompts, générations et scores. Coupler le domaine à Langfuse ou à un backend propriétaire créerait une dépendance forte et un risque de verrouillage, alors que Langfuse est surtout utile pour une partie de la télémétrie.

## Décision

- **OpenTelemetry** est le standard d'instrumentation : traces distribuées, métriques et logs corrélés par `workflow_run_id`, `step_id`, `invocation_id`. Export OTLP (collecteur).
- Le domaine n'appelle aucun outil d'observabilité directement : tout passe par un **port** `Telemetry` / `ObservabilityPort` ; les adaptateurs (`OtelAdapter`, `LangfuseAdapter`) vivent en périphérie.
- **Langfuse est un adaptateur optionnel** pour les traces d'invocation LLM, les versions de prompts et les scores d'évaluation. Son indisponibilité ne bloque pas le chemin critique (export asynchrone, best effort).
- Les données exportées respectent la politique d'expurgation et de classification : pas de secrets, prompts complets uniquement si autorisé.
- Les métriques essentielles (latence, tokens, coût, échecs, approbations, refus d'outils) sont définies dans [`observability.md`](../architecture/observability.md).
- Les prompts restent maîtrisés dans notre registre versionné ; Langfuse les consomme, il n'est pas la source de vérité du registre.

## Alternatives considérées

1. **Langfuse comme unique plateforme d'observabilité** : excellente pour le LLM, mais couplage produit, moins adaptée aux métriques infra/services et risque de dépendance sur le chemin critique.
2. **OpenTelemetry seul (sans plateforme LLM spécialisée)** : standard et suffisant pour traces/métriques, mais moins pratique pour la gestion/évaluation des prompts et des générations LLM.
3. **Solution propriétaire unique (APM + LLM observability)** : verrouillage, coût, contrôle des données.
4. **Logs/queries maison uniquement** : coût de développement élevé, perte des standards de corrélation.

## Conséquences

**Positives**
- Standard ouvert, portabilité des backends, corrélation bout en bout.
- Évaluation et analyse LLM outillées sans coupler le domaine.
- Dégradation gracieuse si Langfuse est indisponible.

**Négatives / risques**
- Deux systèmes à exploiter/aligner (collecteur OTel + Langfuse), avec cohérence des identifiants à maintenir.
- Risque de duplication des données ; coût de stockage des traces à maîtriser.
- La redaction avant export doit être rigoureuse pour éviter toute fuite.

## Références

- [`docs/architecture/observability.md`](../architecture/observability.md)
- [`ADR-0011`](0011-prompts-versionnes-sorties-structurees.md)

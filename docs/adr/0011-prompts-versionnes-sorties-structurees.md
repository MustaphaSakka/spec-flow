# ADR-0011 — Prompts versionnés immuables et sorties structurées validées

- **Statut** : Accepté (M0)
- **Date** : 2026-12-17

## Contexte

Les agents LLM produisent des artefacts qui pilotent l'implémentation et la revue. Si les prompts évoluent sans traçabilité ou si les sorties sont du texte libre, il est impossible de rattacher un résultat à une configuration, de comparer deux versions, d'automatiser la validation ou de prévenir les effets de bord arbitraires d'une réponse mal formée.

## Décision

- **Prompts versionnés et immuables** : chaque prompt est identifié par `(name, version)` et un hash de contenu ; toute modification crée une nouvelle version. Le registre de prompts est la source de vérité (dépôt ou table dédiée immutable), résolu via `PromptRegistry`.
- Chaque invocation référence `prompt_version`, `agent_version`, `model`, `provider` et le schéma de sortie attendu, et ces références sont tracées avec les hashes d'entrées/sorties.
- **Sorties structurées** : chaque agent retourne un objet validé par un **schéma versionné** (`schemaVersion`) ; une sortie non conforme est rejetée sans effet de bord. Le schéma impose l'enveloppe commune (`status`, `summary`, `artifactCandidate`, `citations`, `confidence`).
- Le contenu externe est transmis comme donnée délimitée ; les instructions proviennent des prompts système versionnés.
- Tout changement de prompt ou de modèle est évalué sur le jeu de référence de l'agent avant activation ; en cas de régression, une validation humaine est requise.
- Le port `LlmGateway` abstrait les fournisseurs ; le format structuré est garanti par l'adaptateur ou par validation/retry borné.

## Alternatives considérées

1. **Prompts écrits dans le code, modifiés en place** : simple mais non traçable par invocation, couplage au déploiement, risque de dérive silencieuse.
2. **Sorties en texte libre avec parsing heuristique** : fragile, difficile à valider, augmente les échecs silencieux et l'improvisation.
3. **Prompt management dans un outil tiers (ex. Langfuse/plateforme) comme source de vérité** : pratique pour l'édition, mais couplage au produit et dépendance externe sur le chemin critique ; rejeté comme source de vérité (Langfuse reste observabilité, ADR-0009).
4. **Sorties structurées uniquement via tool calling du fournisseur** : utile mais non universel selon fournisseurs ; l'adaptateur peut l'utiliser, le contrat reste validé côté SpecFlow.

## Conséquences

**Positives**
- Traçabilité et reproductibilité des sorties ; validation systématique avant tout effet.
- Évaluation et comparaison de versions facilitées ; sécurité accrue (effets limités par schéma).
- Indépendance vis-à-vis des fournisseurs et des outils de prompt management.

**Négatives / risques**
- Les changements de prompt exigent un processus versionné (pas d'édition rapide en production) et une évaluation.
- Les schémas stricts peuvent réduire la souplesse et provoquer des échecs de validation à gérer (retries bornés, puis escalade).
- La gestion de deux sources (registre de prompts + invocations) demande de la rigueur ; la cohérence est garantie par les références de version.

## Références

- [`docs/architecture/agents.md`](../architecture/agents.md)
- [`docs/architecture/observability.md`](../architecture/observability.md)
- [`ADR-0004`](0004-runtime-agents-leger.md)
- [`ADR-0009`](0009-observabilite-otel-langfuse.md)

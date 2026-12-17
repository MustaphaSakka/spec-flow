# ADR-0004 — Runtime d'agents léger, sans framework agentique imposé

- **Statut** : Accepté (M0)
- **Date** : 2026-12-17

## Contexte

SpecFlow doit exécuter huit agents spécialisés avec des contrats d'entrée/sortie structurés, des outils bornés, une traçabilité complète et des politiques de sécurité. Plusieurs frameworks agentiques existent (LangGraph, CrewAI, AutoGen, SDK fournisseurs). Les imposer dès maintenant lierait le cœur du système à leur modèle d'exécution, leur abstraction d'outils et leur cycle de vie, alors que l'orchestration est déjà centralisée et déterministe (ADR-0002).

## Décision

Implémenter un **runtime d'agents léger et maîtrisé** dans le module `agent_execution` :

- Une invocation = composer le contexte borné → résoudre le prompt versionné → appeler `LlmGateway` → exécuter les outils autorisés via des ports → valider la sortie par schéma → enregistrer invocation, usage, trace.
- **Aucun framework agentique n'est imposé au domaine.** Un SDK ou framework tiers peut être utilisé **à l'intérieur d'un adaptateur** (ex. `LlmGateway`) s'il est isolé derrière le port et n'exporte ni son état ni ses abstractions.
- Les points d'extension (nouveaux agents, outils, fournisseurs) passent par des contrats explicites et versionnés.
- Toute introduction ultérieure d'un framework dans le cœur de l'exécution devra faire l'objet d'un nouvel ADR avec justification (gain démontré, coût de sortie).

## Alternatives considérées

1. **LangGraph comme orchestrateur et runtime** : graphes, checkpointer et HITL intégrés, mais impose son état et son modèle de persistance, duplique l'orchestrateur déterministe et complexifie l'audit des transitions et l'isolation des politiques.
2. **CrewAI / AutoGen** : orientés collaboration multi-agents autonomes ; contraires à la frontière orchestrateur ↔ agents et aux exigences de contrôle.
3. **SDK fournisseur (ex. Agents SDK) comme socle** : pratique mais crée un couplage fournisseur et une abstraction d'outils hors de notre contrôle de politique.
4. **Aucune abstraction (appels HTTP directs dispersés)** : simple à court terme, mais viole la testabilité, la traçabilité et l'interchangeabilité des fournisseurs.

## Conséquences

**Positives**
- Contrôle total des politiques d'outils, de la traçabilité et de la validation.
- Indépendance vis-à-vis des fournisseurs et frameworks ; tests possibles avec des réponses simulées.
- Surface de dépendances réduite et comportement prévisible.

**Négatives / risques**
- Nous devons construire et maintenir le runtime (boucle d'appels d'outils, gestion des sorties structurées, retries) ; une réinvention de fonctionnalités existantes est possible.
- Les capacités avancées (mémoire longue, graphes complexes) demanderont des développements spécifiques.
- Risque de sur-ingénierie si le runtime grossit : le périmètre doit rester minimal (contrat, contexte, outils, validation, télémétrie).

## Références

- [`docs/architecture/agents.md`](../architecture/agents.md)
- [`ADR-0002`](0002-orchestrateur-deterministe.md)
- [`ADR-0011`](0011-prompts-versionnes-sorties-structurees.md)

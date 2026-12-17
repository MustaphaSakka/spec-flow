# ADR-0025 — MVP Agentic Pipeline and Deterministic Orchestration

- **Statut** : Accepté (MVP-0)
- **Date** : 2026-12-17

## Contexte

SpecFlow dispose des fondations M1 (`github_integration`), M2 (`specification`) et M3.1 (`event_delivery` + `workflow`) : ingestion GitHub, moteur SDD versionné et traçable, livraison fiable des événements, orchestrateur déterministe avec leases/fencing/reprise. Aucun agent spécialisé, runtime d'invocation LLM/outils, workspace Git, sandbox ou création de Pull Request n'existe encore, et les états aval du workflow ne sont pas pilotés.

La priorité du projet est désormais de livrer un **premier pipeline MVP minimaliste, fonctionnel et fiable** couvrant `GitHub Issue → PRD → Spécification → Architecture → Plan → Code → Tests → Review → Pull Request`, sans reconstruire le projet ni complexifier prématurément l'architecture. Les définitions de `docs/architecture/agents.md` et les spécifications OpenSpec existantes restent les références normatives.

## Décision

1. **Conserver exactement les 8 agents spécialisés initiaux** : Product, Specification, Architecture, Planning, Coding, Testing, Review, PR. Leurs responsabilités ne sont ni fusionnées ni étendues : Product → `PRD`, Specification → `FUNCTIONAL_SPECIFICATION`, Architecture → `ARCHITECTURE_DOCUMENT` + `TECHNICAL_SPECIFICATION`, Planning → `IMPLEMENTATION_PLAN` + `TASK`, Coding → `CODE_CHANGE`, Testing → `TEST`/`EVIDENCE`, Review → `REVIEW_REPORT`, PR → création de Pull Request. Les artefacts hors catalogue M2 restent détenus par leurs contextes et référencés via les `ExternalReference` M2 existantes (`CODE_CHANGE`, `TEST`, `EVIDENCE`).
2. **Séparation stricte agents / orchestrateur** : l'orchestrateur `workflow` M3.1 reste seul propriétaire de l'état et des transitions. Les agents reçoivent un contexte borné, retournent un résultat structuré validé et ne communiquent jamais directement entre eux ; ils ne modifient jamais l'état du workflow, n'accèdent ni à la base, ni aux secrets, ni directement aux API externes en dehors de leurs outils autorisés.
3. **Orchestration séquentielle déterministe** : un seul agent/étape actif à la fois par workflow, exécution séquentielle des 8 étapes, aucun parallélisme intra-workflow, aucune délégation autonome, aucun nouveau moteur d'orchestration. Les événements M2 déclenchent les transitions des étapes artefacts ; des résultats d'étape structurés déclenchent les transitions `IMPLEMENTING → TESTING → REVIEWING → AWAITING_PR_APPROVAL/CREATING_PR → COMPLETED/FAILED`.
4. **Contrat de résultat structuré** : toute invocation d'agent produit un résultat versionné avec statut normalisé (`OK`, `NEEDS_CLARIFICATION`, `REFUSED`, `FAILED` et classification d'erreur transitoire/permanente), sortie validée par schéma avant tout effet de bord, provenance/version de prompt/modèle/hashes et idempotence par `(workflow_run_id, step_name, attempt)`. Les erreurs fournisseur/outil sont normalisées avant d'atteindre l'orchestrateur.
5. **Mapping SDD et profil `mvp`** : un profil M2 versionné `mvp` v1, additif, permet la progression séquentielle `PRD → FUNCTIONAL_SPECIFICATION → TECHNICAL_SPECIFICATION / ARCHITECTURE_DOCUMENT → IMPLEMENTATION_PLAN → TASK` sans bloquer les validations intermédiaires par des types futurs ou les dépendances du profil `standard`. Les profils et contrats M2 existants restent inchangés ; aucune extension M2 n'est introduite hors nécessité démontrée (l'extension additive `ExpireApprovalBinding` d'ADR-0024 reste le prérequis du pont d'approbations réelles).
6. **Validations humaines** : portes `SPEC` et `PLAN` obligatoires, porte `PR` activée par défaut et configurable ; aucune porte humaine supplémentaire après le PRD (validation M2 suffisante). Les décisions sont liées au hash exact/à la version de l'artefact ou au hash du manifeste de changement pour la PR. Les agents et `SYSTEM` ne décident jamais. MVP-1 utilise des approbations simulées déterministes ; MVP-2 implémente les approbations réelles persistées (`human_approval`, ADR-0022), l'audit et une CLI opérateur minimale avec identité configurée et rôles explicites, sans API/UI publique.
7. **Qualité, limites et reprise** : maximum 3 itérations de correction configurables par défaut, épuisement → `ESCALATED` ; épuisement de budget → `ESCALATED` ; réutilisation des leases, fencing, retries/backoff, DLQ/replay, outbox/inbox et maintenance M3.1 ; PR idempotente (branche déterministe `specflow/<run-id>`, recherche de PR existante avant création) ; fusion toujours humaine ; aucune purge automatique tant que OQ-06 n'est pas arbitrée.
8. **Réalisation progressive en 6 incréments** : MVP-0 cadrage documentaire (ADR, OpenSpec, roadmap, CLAUDE.md) ; MVP-1 orchestration complète avec agents simulés sans LLM/GitHub sortant/sandbox réelle ; MVP-2 approbations humaines persistées ; MVP-3 agents cognitifs Product/Spécification/Architecture/Planning avec `LlmGateway` réel ou fake CI ; MVP-4 Coding/Testing, workspace Git et sandbox ; MVP-5 Review/PR et complétion. Le fournisseur LLM réel, le choix définitif workspace/sandbox de production, l'identité réelle OIDC/GitHub OAuth, les budgets et la rétention OQ-06 restent des décisions ouvertes à trancher avant les incréments concernés.
9. **Sécurité et intégrations** : prototype sandbox = conteneur durci non-root, réseau désactivé, limites de ressources, éphémère ; GitHub App limitée à `contents: write` et `pull_requests: write`, sans permission ni opération de fusion/fermeture/approbation de PR ; mode fake déterministe en CI ; aucun secret dans prompts, logs, traces ou sandbox.
10. **Observabilité** : réutilisation d'OpenTelemetry technique existant et ajout prévu des traces d'invocation agent, d'appels LLM, d'outils et de sandbox ; Langfuse reste optionnel derrière une abstraction ; aucun système avancé d'évaluation des agents en MVP-0.

## Alternatives considérées

1. **Nouveau moteur d'orchestration (ex. LangGraph) ou second orchestrateur** : duplique l'orchestrateur déterministe M3.1, impose son état et son modèle de persistance, complique l'audit et viole ADR-0002/0004 ; rejeté.
2. **Agents autonomes, communication directe ou délégation entre agents** : état non déterministe, responsabilités floues, difficile à tester et à auditer ; rejeté au profit d'un orchestrateur central séquentiel.
3. **Parallélisme multi-agents dès le MVP** : complexité de concurrence, d'idempotence et de gestion d'erreurs sans besoin fonctionnel démontré ; rejeté.
4. **Système générique de plugins d'agents / framework agentique imposé** : sur-ingénierie pour 8 agents bornés et couplage à un fournisseur/framework ; rejeté (ADR-0004).
5. **Attendre toutes les briques M3.2/M4 avant tout parcours** : retarde la valeur et la validation du contrôle déterministe ; rejeté au profit d'incréments progressifs avec agents simulés puis réels.
6. **Introduire de nouveaux types d'artefacts M2 pour code/tests/revue/PR** : mélange les responsabilités des contextes et élargit inutilement le contrat SDD ; rejeté au profit des `ExternalReference` existantes et des contextes propriétaires.
7. **Utiliser le profil SDD `standard` dès le début** : ses dépendances de types requis bloquent les validations intermédiaires (PRD/spec) avant l'existence des étapes futures ; rejeté au profit d'un profil `mvp` additif.
8. **Complexités avancées (gouvernance générique, évaluation agents, plugins, orchestration dynamique, API/UI publique)** : n'apportent pas le parcours MVP et augmentent le risque ; reportées hors MVP.

## Conséquences

**Positives**
- Parcours MVP clair, borné et testable progressivement, réutilisant M1/M2/M3.1 sans rupture.
- Orchestration déterministe, audit/reaissance fiables et responsabilités agents inchangées.
- Chemin rapide vers un pipeline complet testable avec agents simulés avant toute dépendance LLM/sandbox/GitHub.
- Sécurité et moindre privilège préservés (agents non décideurs, sandbox, GitHub App sans fusion, aucun secret dans les traces).

**Négatives / risques**
- Exécution séquentielle plus lente qu'une orchestration parallèle ; choix assumé pour le MVP.
- Mapping partiel M2/code/tests/revue/PR à maintenir via références externes et contextes dédiés.
- Le profil `mvp` étant moins contraignant que `standard`, la complétude finale repose sur les gardes du workflow et la porte qualité.
- Dépendances ouvertes à trancher avant les incréments concernés : fournisseur/modèle LLM (MVP-3), workspace/sandbox de production (MVP-4), identité réelle OIDC/GitHub OAuth (MVP-2/3), budgets et rétention OQ-06.
- Le nombre d'incréments impose une discipline de revue et de non-régression entre MVP-1 et MVP-5.

## Références

- [`docs/architecture/agents.md`](../architecture/agents.md)
- [`openspec/changes/mvp-agentic-pipeline/`](../../openspec/changes/mvp-agentic-pipeline/)
- [`docs/roadmap.md`](../roadmap.md)
- [`docs/architecture/workflow-orchestrator.md`](../architecture/workflow-orchestrator.md)
- [`docs/architecture/sdd-engine.md`](../architecture/sdd-engine.md)
- [`docs/specifications/sdd-artifacts.md`](../specifications/sdd-artifacts.md)
- [`docs/architecture/observability.md`](../architecture/observability.md)
- [`docs/architecture/open-questions.md`](../architecture/open-questions.md)
- [`ADR-0002`](0002-orchestrateur-deterministe.md), [`ADR-0004`](0004-runtime-agents-leger.md), [`ADR-0007`](0007-sandbox-isolation.md), [`ADR-0008`](0008-github-app.md), [`ADR-0009`](0009-observabilite-otel-langfuse.md), [`ADR-0011`](0011-prompts-versionnes-sorties-structurees.md), [`ADR-0019`](0019-contrats-agents-frontieres-sdd.md), [`ADR-0022`](0022-human-approval-bounded-context.md), [`ADR-0024`](0024-extension-additive-expiration-liaison-approbation.md)

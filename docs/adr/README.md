# Décisions architecturales (ADR)

Chaque décision structurante est consignée dans un ADR : **contexte**, **décision**, **alternatives envisagées**, **conséquences**. Les ADR sont immuables une fois acceptées ; une révision crée un nouvel ADR qui remplace le précédent (`Superseded by`).

## Index

| ADR | Titre | Statut | Thèmes |
|---|---|---|---|
| [ADR-0001](0001-modular-monolith-hexagonal.md) | Monolithe modulaire en architecture hexagonale | Accepté | Architecture |
| [ADR-0002](0002-orchestrateur-deterministe.md) | Orchestrateur déterministe propriétaire de l'état | Accepté | Orchestration, agents |
| [ADR-0003](0003-postgresql-outbox.md) | PostgreSQL source de vérité et outbox transactionnel, sans broker en v0 | Accepté | Persistance, fiabilité |
| [ADR-0004](0004-runtime-agents-leger.md) | Runtime d'agents léger, sans framework agentique imposé | Accepté | Agents |
| [ADR-0005](0005-artefacts-sdd-immuables.md) | Artefacts SDD immuables, versionnés et traçables par hash | Accepté | SDD, données |
| [ADR-0006](0006-approbations-humaines-conditionnelles.md) | Approbations humaines conditionnelles liées au risque et au hash | Accepté | Gouvernance, sécurité |
| [ADR-0007](0007-sandbox-isolation.md) | Exécution de code et de tests en bac à sable isolé | Accepté | Sécurité |
| [ADR-0008](0008-github-app.md) | GitHub App en moindre privilège, sans fusion automatique | Accepté | Sécurité, intégration |
| [ADR-0009](0009-observabilite-otel-langfuse.md) | Observabilité OpenTelemetry avec Langfuse derrière un port | Accepté | Observabilité |
| [ADR-0010](0010-etat-log-evenements.md) | État courant + log d'événements, sans event sourcing complet | Accepté | Persistance |
| [ADR-0011](0011-prompts-versionnes-sorties-structurees.md) | Prompts versionnés immuables et sorties structurées validées | Accepté | Agents, qualité |
| [ADR-0012](0012-ingestion-github-webhooks-outbox.md) | Ingestion GitHub : module dédié, signature HMAC et outbox `WorkflowRequested` | Accepté | M1, intégration |
| [ADR-0013](0013-activation-label-unicite-issue.md) | Activation opt-in par label et unicité par Issue (OQ-08, OQ-09) | Accepté | M1, produit |
| [ADR-0014](0014-persistance-outillage-m1.md) | Persistance et outillage M1 : SQLAlchemy Core, psycopg 3, Alembic, Pytest (OQ-13) | Accepté | M1, technique |
| [ADR-0015](0015-format-canonique-json-content-addressable.md) | Format canonique JSON et stockage de contenus adressé par hash | Accepté | M2, SDD, données |
| [ADR-0016](0016-cycle-vie-supersession-obsolescence.md) | Cycle de vie des artefacts, supersession et propagation d'obsolescence | Accepté | M2, SDD |
| [ADR-0017](0017-validation-deterministe-analyse-llm-consultative.md) | Validation déterministe première, analyse sémantique LLM consultative | Accepté | M2, validation |
| [ADR-0018](0018-tracabilite-graphe-type-references-externes.md) | Graphe de traçabilité typé et références externes | Accepté | M2, traçabilité |
| [ADR-0019](0019-contrats-agents-frontieres-sdd.md) | Contrats applicatifs des agents et frontières SDD / Human Approval / Workflow | Accepté | M2, agents, gouvernance |
| [ADR-0020](0020-event-delivery-at-least-once-inbox-leases.md) | Consommation fiable des outbox : at-least-once, inbox transactionnelle, leases et DLQ | Accepté (M3) | M3, événements, fiabilité |
| [ADR-0021](0021-workflow-orchestrator-deterministe.md) | Workflow Orchestrator déterministe et durable | Accepté (M3) | M3, orchestration |
| [ADR-0022](0022-human-approval-bounded-context.md) | Human Approval : bounded context autonome et intégration sans couplage | Accepté (M3) | M3, approbation, gouvernance |
| [ADR-0023](0023-decoupage-m3-increments.md) | Découpage de M3 en deux incréments livrables (M3.1 / M3.2) | Accepté (M3) | M3, delivery |
| [ADR-0024](0024-extension-additive-expiration-liaison-approbation.md) | Extension additive M2 : commande explicite d'expiration d'une liaison d'approbation | Accepté (M3, exception autorisée) | M3, M2, approbation |
| [ADR-0025](0025-mvp-agentic-pipeline-deterministic-orchestration.md) | MVP Agentic Pipeline and Deterministic Orchestration | Accepté (MVP-0) | MVP, orchestration, agents, approbation |
| [ADR-0026](0026-mvp-2-approbations-humaines-persistees-identite-locale.md) | MVP-2 : approbations humaines persistées minimales et identité locale | Accepté (MVP-2) | MVP, human_approval, sécurité |
| [ADR-0027](0027-mvp-3-cognitive-agents-llm-gateway.md) | MVP-3 : agents cognitifs derrière LlmGateway et fournisseur OpenAI-compatible configurable | Accepté (MVP-3) | MVP, LLM, agents |
| [ADR-0028](0028-mvp-4-workspace-sandbox-coding-testing.md) | MVP-4 : workspace Git isolé, sandbox conteneurisée durcie, agents Coding/Testing réels | Accepté (MVP-4) | MVP, workspace, sandbox, code |
| [ADR-0029](0029-mvp-5-review-pr-github-outbound.md) | MVP-5 : Review/PR réels, approbation liée à la proposition et livraison GitHub contrôlée | Accepté (MVP-5, validation réelle GitHub différée) | MVP, Review, PR, GitHub App, approbation |

## Conventions

- Format : titre, statut, contexte, décision, alternatives, conséquences.
- Numérotation séquentielle à quatre chiffres ; nom de fichier `NNNN-slug.md`.
- Un ADR documente une décision, pas un choix d'implémentation local.
- Toute proposition OpenSpec qui contredit un ADR doit le mentionner et proposer un ADR de remplacement.

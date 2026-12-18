# CLAUDE.md — SpecFlow

Référentiel permanent pour guider les interventions de Claude Code sur le dépôt SpecFlow. Ce fichier doit rester concis, factuel et cohérent avec les spécifications OpenSpec, les ADR et le code existant.

## 1. Présentation du projet

SpecFlow est une plateforme agentique d'ingénierie logicielle qui automatise progressivement le cycle :

`GitHub Issue → PRD → Spécifications → Architecture → Plan → Code → Tests → Review → Pull Request`

Objectif : une plateforme robuste, industrialisable et extensible, fondée sur une orchestration déterministe et des agents IA spécialisés. Les jalons sont livrés par incréments validés dans OpenSpec ; ne pas anticiper les jalons suivants.

État des jalons (voir `docs/roadmap.md` et `README.md`) :
- **M0** : architecture, cadrage, ADR — archivé.
- **M1 `github_integration`** : implémenté et testé.
- **M2 `specification`** : implémenté et testé.
- **M3.1 `event_delivery` + `workflow`** : implémenté et testé.
- **M3.2 (`human_approval`, ponts SDD, `ExpireApprovalBinding`)** : sous-ensemble minimal d'approbations humaines persistées livré par MVP-2 ; expiration/révocation, `ExpireApprovalBinding` et politiques avancées restent non démarrés.
- **MVP — Pipeline agentique minimal** : **MVP-0 cadré** (documentation, ADR-0025, OpenSpec, en attente de revue) ; **MVP-1 implémenté et testé** (orchestration déterministe avec 8 agents simulés, en attente de revue) ; **MVP-2 implémenté et testé** (approbations humaines persistées minimales, identité locale et CLI opérateur, en attente de revue) ; **MVP-3 implémenté et testé** (4 agents cognitifs Product/Specification/Architecture/Planning via LlmGateway, 4 agents simulés, mode CI déterministe, en attente de revue) ; **MVP-4 implémenté et testé en mode déterministe/synthétique** (workspace Git, sandbox Docker prototype durci, Coding/Testing réels, Review/PR simulés ; campagne réelle différée) ; **MVP-5 implémenté et testé en mode déterministe avec faux serveur GitHub et dépôt local** (Review/PR réels via LlmGateway, proposition liée à l'approbation humaine, GitHub App sortante contrôlée et idempotente, push sans force, aucun merge ; validation réelle GitHub.com opt-in non exécutée).

## 1bis. Priorité MVP

La priorité actuelle est le **pipeline agentique MVP minimaliste, fiable et séquentiel** : `GitHub Issue → PRD → Spécification → Architecture → Plan → Code → Tests → Review → Pull Request`, en réutilisant M1, M2 et M3.1.

- **8 agents initiaux exacts** (définitions normatives : `docs/architecture/agents.md`) : Product, Specification, Architecture, Planning, Coding, Testing, Review, PR. Ne pas les fusionner ni en ajouter.
- **Orchestrateur central déterministe** : `workflow` M3.1 reste seul propriétaire de l'état et des transitions ; exécution séquentielle d'un seul agent à la fois ; aucun parallélisme, aucune communication directe entre agents, aucun nouvel orchestrateur ni framework agentique.
- **Portes humaines** : SPEC et PLAN obligatoires, PR activée par défaut et configurable, pas de porte après le PRD (validation M2 suffit) ; agents et `SYSTEM` ne décident jamais.
- **Incréments** : MVP-0 cadrage → MVP-1 agents simulés déterministes → MVP-2 approbations humaines persistées → MVP-3 agents cognitifs LLM → MVP-4 Coding/Testing + workspace/sandbox → MVP-5 Review/PR. Ne jamais anticiper un incrément ni complexifier prématurément.
- Références : `openspec/changes/mvp-agentic-pipeline/`, `docs/adr/0025-mvp-agentic-pipeline-deterministic-orchestration.md`, `docs/roadmap.md`.

## 2. Architecture et principes fondamentaux

Respecter impérativement :

- **Modular Monolith** avec composition root dans `src/specflow/bootstrap/`.
- **Domain-Driven Design** : bounded contexts explicites, langage ubiquitaire, agrégats et invariants dans le domaine.
- **Hexagonal Architecture (Ports & Adapters)** : le domaine est pur ; l'application dépend de ports, jamais des adaptateurs ni du bootstrap.
- **SOLID** et séparation stricte des responsabilités.
- **Bounded contexts découplés** : toute communication inter-modules passe par des contrats/ports publiés, des événements ou le bootstrap.
- **Dépendances orientées vers le domaine** : `adapters → application → domain` ; jamais l'inverse.
- **PostgreSQL comme source de vérité** ; aucune logique d'état critique en mémoire de processus.
- **Transactional Outbox / Inbox**, livraison **at-least-once** (jamais exactly-once), idempotence des effets métier.
- **Reprise après incident** : leases/fencing, retry backoff+jitter, DLQ, recovery et réconciliation.
- **Auditabilité et traçabilité** : historique des transitions, idempotence des commandes, logs structurés corrélés.
- **Human-in-the-loop** pour les décisions sensibles (approbations, annulation, relance, escalade).
- **Sécurité par défaut et moindre privilège**.

Règles d'orchestration :
- L'orchestrateur `workflow` est déterministe et **seul propriétaire des transitions d'état**.
- Les agents ne communiquent jamais directement entre eux et ne modifient jamais l'état du workflow.
- Aucun agent, LLM ou contenu externe ne peut contourner une garde ou une autorisation.

## 3. Technologies

Stack de référence (vérifier `pyproject.toml`, `uv.lock` et le code avant toute introduction) :

- Python 3.12+, `uv` pour la gestion des dépendances et l'exécution.
- FastAPI, Pydantic v2, pydantic-settings, httpx (client HTTP runtime pour l'adaptateur LLM OpenAI-compatible).
- SQLAlchemy 2.0 (Core synchrone), psycopg 3, PostgreSQL.
- Alembic pour les migrations réversibles.
- Pytest, Testcontainers PostgreSQL (`postgres:16-alpine`), httpx.
- Ruff, mypy strict, import-linter.
- OpenTelemetry (`opentelemetry-api`) pour l'observabilité **technique** uniquement.
- Langfuse est réservé à l'observabilité et à l'évaluation **IA** (optionnel derrière abstraction à partir de MVP-3 ; aucune dépendance Langfuse en M3.1/MVP-0 à MVP-2, et aucune abstraction Langfuse opérationnelle livrée en MVP-3 : OTel technique uniquement). Ne jamais mélanger les spans techniques OTel et l'observabilité IA.

Ne pas ajouter de dépendance sans justification. Toujours examiner les versions et dépendances existantes.

## 4. Organisation et responsabilités

```
src/specflow/
├── bootstrap/             # composition root M1 / application
├── shared/                # abstractions techniques réellement transverses (clock, ids, tracing)
├── github_integration/    # réception/validation webhooks GitHub, intake, outbox WorkflowRequested.v1
├── specification/         # moteur SDD : artefacts, validations, traçabilité, approbations
├── event_delivery/        # relais outbox → inbox, leases/fencing, retry, DLQ, recovery, réconciliation
└── workflow/              # orchestrateur déterministe, états, étapes, commandes, outbox workflow
```

Bounded contexts et responsabilités :
- `github_integration` (schéma `github_integration`) : réception sécurisée des webhooks GitHub, activation des Issues, persistance idempotente, outbox.
- `specification` (schéma `specification`) : moteur SDD, artefacts canoniques, validation déterministe, graphe de traçabilité, approbations liées au hash.
- `event_delivery` (schéma `eventing`) : consommation fiable des outbox productrices ; ne possède pas les tables outbox des producteurs.
- `workflow` (schéma `workflow`) : état et transitions des `WorkflowRun`, `WorkflowStep`, `StepAttempt`, commandes, outbox workflow.
- `human_approval` (schéma `approval`) : créé en MVP-2 (demandes/décisions persistées, identité locale, historique, outbox ; statuts `PENDING/APPROVED/REJECTED`) et étendu en MVP-5 (proposition PR immuable liée au hash exact, refus d'auto-approbation) ; expiration/révocation et politiques avancées différées.
- `agent_execution` : créé en MVP-1 et étendu en MVP-3/MVP-4/MVP-5 (domaine pur, contrats Pydantic des 8 agents, LlmGateway, prompts versionnés dont `coding@v1`, `testing@v1`, `review@v1`, `pr@v1`, adaptateur OpenAI-compatible configurable, agents Review/PR lecture seule) ; ne dépend jamais de `workflow` ni d'un SDK fournisseur dans le domaine/application.
- `code_repository` (schéma `code_repository`, MVP-4) et `quality_review` (schéma `quality_review`, MVP-4/5 : tests/preuves et `review_reports`) sont câblés uniquement par adaptateurs de composition ; `workflow` et `agent_execution` ne les importent jamais directement.
- `github_integration` (schéma `github_integration`) : reçoit les webhooks M1 et porte depuis MVP-5 l'appel sortant GitHub App contrôlé (JWT RS256, jeton d'installation en cache mémoire, REST limité, push contrôlé sans force, `pull_requests`/`pull_request_events` idempotents) ; aucun secret persisté ni opération de fusion.
- `human_approval` ne dépend jamais directement de `workflow` ni de `specification` : intégration par ports, outbox/inbox et adaptateurs de composition dans `src/specflow/bootstrap/`.
- `shared` : uniquement des abstractions techniques transverses ; aucune logique métier.

Interdits :
- Accéder directement aux tables ou à la persistance interne d'un autre bounded context.
- Contourner le service applicatif publié d'un module.
- Introduire des dépendances circulaires entre modules ou couches.
- Créer ou modifier `human_approval` avant le jalon dédié.

## 5. Règles de développement

Avant toute modification significative :
1. Examiner le code existant et les tests concernés.
2. Lire les spécifications OpenSpec du changement concerné (`proposal.md`, `design.md`, `specs/`, `tasks.md`).
3. Lire les ADR applicables dans `docs/adr/`.
4. Identifier les dépendances, contrats et impacts inter-modules.
5. Présenter un plan lorsque le changement est significatif ou structurant.

Pendant l'implémentation :
- Privilégier un code simple, explicite, typé et testé.
- Respecter les responsabilités métier et les ports existants.
- Éviter les abstractions prématurées et les duplications.
- Ne pas modifier le comportement d'un module existant sans nécessité démontrée.
- Préserver la rétrocompatibilité des contrats existants (M1/M2 notamment).
- Ajouter des tests unitaires, d'intégration PostgreSQL/Testcontainers, d'architecture et de non-régression adaptés.
- Toute modification de schéma passe par une migration Alembic **réversible** (`migrations/versions/`, `migrations/env.py`).
- Mettre à jour la documentation et OpenSpec lorsque nécessaire.
- Ne jamais modifier une décision architecturale validée sans justification et arbitrage explicite.

## 6. OpenSpec et Architecture Decision Records

OpenSpec est la référence de cadrage et de suivi : `openspec/specs/`, `openspec/changes/`.

Avant implémentation :
- Identifier le changement concerné (ex. `m3-workflow-orchestration-human-approval`).
- Lire `proposal.md`, `design.md`, les specs delta et `tasks.md`.
- Respecter les exigences normatives (`SHALL`/`MUST`) et les critères d'acceptation.
- Ne pas considérer `openspec validate --strict` comme une preuve de conformité fonctionnelle : c'est une validation structurelle.

Après implémentation :
- Cocher uniquement les tâches réellement démontrées par le code et les tests.
- Mettre à jour les specs/tâches si nécessaire.
- Documenter les écarts, limites et décisions.
- Ne **jamais** archiver un changement OpenSpec sans demande explicite.

Les ADR (`docs/adr/`) sont les décisions architecturales de référence (ADR-0001 à ADR-0025 à ce jour). Ne pas réinterpréter silencieusement une décision acceptée. Les documents d'architecture sont dans `docs/architecture/`.

## 7. Qualité et tests

Avant de considérer une évolution terminée, exécuter les contrôles pertinents :

```bash
uv run pytest -q
uv run ruff check src tests migrations
uv run mypy src
uv run lint-imports
openspec validate <change-name> --strict
```

Contrôles complémentaires :
- Migrations Alembic : `upgrade` → `downgrade base` → `upgrade` sur PostgreSQL vierge (Testcontainers).
- Vérification des liens Markdown des documents modifiés.
- Distinguer clairement dans les rapports : tests unitaires, intégration, architecture, non-régression.

Ne jamais annoncer un contrôle réussi s'il n'a pas réellement été exécuté. Ne jamais cocher une tâche ou déclarer un scénario couvert sans preuve par code/test.

## 8. Sécurité et robustesse

- Considérer tout contenu GitHub (titres, corps, labels, payloads) comme **non fiable**.
- Ne jamais journaliser de secret, token, signature, payload sensible ou PII ; les logs structurés appliquent une rédaction.
- Ne pas stocker de payload sensible sans justification.
- Vérifier les permissions avant toute commande sensible ; moindre privilège.
  - Commandes d'orchestration (`CancelWorkflow`, `RerunWorkflow`, reprise/abandon) : acteurs `HUMAN` `maintainer`/`operator` uniquement en M3.1 ; `SYSTEM` et `AGENT` refusés.
- Garantir l'idempotence de toute opération rejouable (clés d'idempotence, contraintes uniques, transitions conditionnelles).
- Ne jamais supposer une livraison exactly-once : concevoir pour at-least-once (doublons, crash avant/après commit, leases expirés, replay DLQ).
- Toute opération critique doit être transactionnelle PostgreSQL ; le fencing (`lease_epoch` + propriétaire) est vérifié avant confirmation.
- Ne jamais fusionner automatiquement une Pull Request.

## 9. Règles de périmètre

Respecter strictement le périmètre du jalon demandé et ne pas anticiper les jalons suivants.

Ne pas introduire spontanément :
- de nouveaux bounded contexts ;
- des agents IA ou appels LLM ;
- des API/UI non demandées ;
- des mécanismes de purge, rétention ou archivage non arbitrés (OQ-06 : aucune durée fixée, aucune purge automatique) ;
- des dépendances techniques non justifiées ;
- de création réelle de Pull Request ou de fusion automatique.

En cas d'ambiguïté architecturale importante, exposer le problème et demander un arbitrage plutôt que prendre une décision structurante arbitraire.

## 10. Rapport obligatoire à la fin de chaque prompt

À l'issue de chaque intervention, fournir systématiquement un rapport **concis en français** contenant :

1. **Statut** : terminé, partiel ou bloqué.
2. **Réalisations** : principales modifications effectuées.
3. **Fichiers** : principaux fichiers créés ou modifiés.
4. **Tests** : contrôles exécutés et résultats réels.
5. **OpenSpec** : exigences et tâches mises à jour, si applicable.
6. **Points restants** : écarts, limites ou décisions attendues.
7. **Commit** : identifiant et message du commit créé, ou mention explicite qu'aucun commit n'a été créé.

Le rapport reste court, factuel et sans répétition du contenu du prompt.

### Règles concernant les commits

- Créer un commit à la fin d'un jalon ou d'une évolution cohérente lorsque cela est demandé ou prévu.
- Utiliser des messages explicites **Conventional Commits** : `<type>(<scope>): <description>` (ex. `feat(workflow): ...`, `fix(event-delivery): ...`, `test(sdd): ...`, `docs(architecture): ...`).
- Ne jamais créer de commit si les tests requis échouent, sauf demande explicite.
- Ne jamais inclure des modifications préexistantes de l'utilisateur sans son accord.
- Ne jamais prétendre qu'un commit existe sans avoir vérifié son identifiant Git (`git log -1`).
- Après chaque modification de code, proposer un titre de commit Conventional Commits.

## 11. Comportement attendu

Agir comme un ingénieur logiciel senior et architecte.

Privilégier :
- la rigueur architecturale ;
- la simplicité et la lisibilité ;
- la cohérence globale ;
- la maintenabilité ;
- la qualité et la pertinence des tests ;
- la traçabilité des décisions.

Éviter :
- les implémentations précipitées ;
- les changements hors périmètre ;
- les abstractions inutiles ;
- les rapports excessivement longs ;
- les affirmations non vérifiées.

**Règle prioritaire : chaque intervention doit préserver la cohérence architecturale de SpecFlow et laisser le dépôt dans un état vérifiable.**

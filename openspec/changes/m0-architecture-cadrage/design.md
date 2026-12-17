# Design — M0 : Socle architectural de SpecFlow

## Context

Voir `proposal.md` pour la motivation et `specs/` pour les comportements attendus. Le dépôt est vierge (aucun code, seuls `LICENSE` et OpenSpec). Les choix ci-dessous posent les fondations des phases M1+, sans implémentation. Les documents détaillés de référence vivent dans `docs/` ; ce document synthétise les décisions structurantes et renvoie aux ADR correspondants.

## Goals / Non-Goals

**Goals:**
- Frontières explicites entre orchestrateur déterministe, agents cognitifs, artefacts SDD et systèmes externes.
- Traçabilité de bout en bout : Issue → PRD → Specification → Plan → Code → Tests → Evidence → PR.
- Sécurité par conception : moindre privilège, isolation d'exécution, protection contre la prompt injection, humain décideur final.
- Simplicité opérationnelle : un déployable, une base de données, aucun broker ni framework agentique imposé en v0.
- Évolutivité : ports/adaptateurs permettant de remplacer fournisseurs LLM, stockage, messagerie ou sandbox sans toucher au domaine.

**Non-Goals:**
- Implémenter agents, orchestrateur, API, schémas SQL ou infrastructure.
- Multi-tenant complet, marketplace d'agents, UI d'administration.
- Fusion automatique de Pull Requests.
- Orchestration distribuée multi-services ou event sourcing intégral.

## Decisions

### D1 — Modular monolith hexagonal
Un seul déployable Python 3.12 (FastAPI en bordure, worker pour l'orchestration), découpé en modules alignés sur les bounded contexts : `workflow`, `agent_execution`, `specification`, `human_approval`, `code_repository`, `quality_review`, plus `governance` (policies) et `observability` (instrumentation). Chaque module possède son schéma PostgreSQL et ne communique que par ports applicatifs publiés ou événements durables. Un monolithe modulaire réduit le coût cognitif et opérationnel ; le découpage interne permet une extraction ultérieure si un besoin réel apparaît. *(ADR-0001)*

### D2 — Orchestrateur déterministe, agents non autonomes
Le module `workflow` possède la machine à états et les transitions. Les agents ne choisissent ni les étapes, ni les boucles, ni les validations : ils exécutent une tâche bornée sur un contexte explicite et retournent un artefact structuré validé par schéma. Les contrats d'agent (entrées, sorties, outils) sont définis dans `docs/architecture/agents.md`. *(ADR-0002, ADR-0004)*

### D3 — Machine à états persistée et outbox transactionnel
L'état est stocké comme état courant + log d'événements append-only (pas d'event sourcing complet) avec verrou optimiste. Chaque transition enregistre état, événement métier et ligne d'outbox dans la même transaction PostgreSQL. Un worker réclame les messages via `FOR UPDATE SKIP LOCKED`. Pas de broker en v0 ; le port de publication permettant d'ajouter un bus plus tard. *(ADR-0003, ADR-0010)*

### D4 — Idempotence et reprise
- Commandes : clé d'idempotence unique + résultat enregistré ; doublon → même résultat.
- Événements : livraison au moins une fois + table de déduplication chez les consommateurs.
- Étapes/agents : clé d'invocation `(run_id, step, tentative)` ; une invocation terminée retourne son résultat enregistré.
- Effets externes : nommage déterministe de branche, recherche de PR existante avant création, baux (leases) avec expiration pour les workers. *(ADR-0003)*

### D5 — SDD comme modèle de données de premier ordre
Les artefacts (`Issue`, `PRD`, `Specification`, `ImplementationPlan`, `CodeChange`, `TestEvidence`, `ReviewReport`, `PullRequestRecord`) sont versionnés, immuables, identifiés par hash de contenu et reliés par une lignée explicite (`derives_from`, `supersedes`, `implements`, `verifies`). Une approbation référence le hash exact. Le contenu est stocké dans un magasin d'objets adressé par hash ; les métadonnées dans PostgreSQL. *(ADR-0005)*

### D6 — Approbations humaines conditionnelles liées au risque
Un moteur de politique (`governance`) classe le risque (catégorie de changement, chemins sensibles, taille, rupture de contrat, échecs de portes, budget) et détermine les portes requises. Une porte crée une `ApprovalRequest` liée à un hash d'artefact ; la décision est valable uniquement pour ce hash, expire et peut être révoquée. Un agent ne peut jamais approuver ; la fusion reste humaine. *(ADR-0006)*

### D7 — Sécurité par défaut
- Contenu non fiable (Issue, commentaires, dépôt, sorties d'outils) traité comme données délimitées, jamais comme instructions.
- Politique d'outils en liste blanche par agent, appliquée par le runtime hors du contrôle du LLM.
- Exécution de code/tests dans un bac à sable éphémère, non-root, réseau restreint, ressources bornées.
- Secrets via gestionnaire dédié, jamais dans prompts/artefacts/logs.
- GitHub App avec jetons d'installation courts et permissions minimales ; aucune permission de fusion ni de push protégé.
- Journal d'audit append-only chaîné par hash. *(ADR-0007, ADR-0008)*

### D8 — Fournisseurs LLM et observabilité derrière des ports
`LlmGateway` abstrait fournisseur/modèle, expose sorties structurées (JSON schema), tokens, coût, latence et trace. `ObservabilityPort` émet traces OpenTelemetry ; un adaptateur Langfuse optionnel enrichit l'observabilité prompts/LLM sans devenir une dépendance du domaine. Prompts versionnés dans un registre immuable. *(ADR-0009, ADR-0011)*

### D9 — Dépendances entre modules
```
workflow ──ports──▶ agent_execution, specification, human_approval,
                     code_repository, quality_review, governance
specification ◀── références d'artefacts ── (autres modules, via IDs/hashes)
governance  ◀── évalué par ── workflow
observability ◀── instrumentation transverse (adaptateurs)
```
Aucun module n'importe le domaine interne d'un autre. Les adaptateurs d'infrastructure (PostgreSQL, GitHub, LLM, sandbox, stockage d'objets, secrets, OTel/Langfuse) sont assemblés dans un unique composition root. Les tables ne sont jamais lues en travers d'un module.

### D10 — Machine à états cible
États : `RECEIVED`, `ANALYZING`, `SPECIFYING`, `AWAITING_SPEC_APPROVAL`, `ARCHITECTING`, `PLANNING`, `AWAITING_PLAN_APPROVAL`, `IMPLEMENTING`, `TESTING`, `REVIEWING`, `AWAITING_PR_APPROVAL`, `CREATING_PR`, `ESCALATED`, `COMPLETED`, `FAILED`, `CANCELLED`. Les états `AWAITING_*` et `ESCALATED` sont suspendus (aucun worker actif). Les transitions complètes, événements et règles de reprise sont dans `docs/workflows/state-machine.md`.

### D11 — Couverture des capacités
Chaque bounded context correspond à une capacité OpenSpec (`workflow-orchestration`, `agent-execution`, `specification-management`, `human-approval`, `code-repository`, `quality-review`) plus deux capacités transverses (`governance-security`, `observability-evaluation`).

## Risks / Trade-offs

- **Monolithe modulaire mal cloisonné** → frontières vérifiées par conventions d'importation et tests d'architecture ; extraction possible via ports.
- **Outbox PostgreSQL sans broker** → latence accrue et couplage au polling ; acceptable à l'échelle cible M0, port de publication remplaçable.
- **Suspension longue des approbations** → aucun thread ni worker bloqué : l'état est persisté et la reprise se fait par commande.
- **Coût et dérive des agents** → budgets, nombre maximal d'itérations, sorties schémas, évaluation continue.
- **Prompt injection résiduelle** → la défense repose sur les politiques d'outils hors LLM et les portes humaines, pas sur la robustesse supposée du modèle.
- **Sécurité du bac à sable** → dépend de l'isolation hôte (conteneur/gVisor) ; à durcir et tester avant M3.
- **Dépendance à GitHub** → adaptateur isolé, idempotence et réconciliation ; pas de fusion automatique.

## Open Questions

Voir `docs/architecture/open-questions.md` pour la liste priorisée (choix du runtime de sandbox, fournisseurs LLM autorisés et résidence des données, modèle de rôles/authentification des approbateurs, stratégie de stockage objet, seuils de risque par défaut, plateforme d'évaluation). Aucune de ces questions ne remet en cause les specs ou le découpage ci-dessus ; elles seront tranchées avant les phases concernées.

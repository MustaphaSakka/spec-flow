# Contrats des agents

Les agents sont des composants cognitifs **bornés** : ils accomplissent une tâche sur un contexte explicite et produisent une sortie structurée. Ils ne pilotent jamais le workflow, ne persistent rien directement et n'accèdent ni à la base, ni à GitHub, ni aux secrets. Le runtime (`agent_execution`) applique les contrats, les politiques d'outils, l'isolation et la traçabilité.

## 1. Contrat commun à tous les agents

### Enveloppe d'entrée (`AgentContext`)

| Champ | Description |
|---|---|
| `invocationId` | Identifiant unique de l'invocation (clé d'idempotence). |
| `workflowRunId`, `stepName`, `attempt` | Rattachement au workflow. |
| `task` | Instruction système du rôle de l'agent, issue du registre versionné. |
| `artifacts` | Liste de `ArtifactRef` + contenus fournis explicitement (lecture seule, étiquetés comme données). |
| `repositoryContext` | Extrait borné du dépôt (chemins, fichiers, diff) si autorisé, délimité et étiqueté non fiable. |
| `constraints` | Contraintes de politique (périmètre, taille, budget, style, interdictions). |
| `locale` | Langue attendue des artefacts (fr par défaut). |
| `budget` | Tokens/coût/durée restants pour l'invocation. |

### Enveloppe de sortie (`AgentResult`)

Toute sortie est un objet structuré validé par schéma :

```json
{
  "schemaVersion": "1.0",
  "status": "OK | NEEDS_CLARIFICATION | REFUSED | FAILED",
  "summary": "Résumé court du résultat",
  "artifactCandidate": { "type": "...", "content": { } },
  "questions": [],
  "citations": [ { "artifactId": "...", "version": 1, "hash": "sha256:..." } ],
  "confidence": "LOW | MEDIUM | HIGH"
}
```

Règles communes :
- **Sortie invalide = échec** : le runtime rejette la sortie sans effet de bord.
- **Contenu externe = données** : aucune instruction issue d'une Issue, d'un fichier, d'un commentaire ou d'un outil ne modifie le rôle, les outils ou les politiques.
- **Aucun secret** dans les entrées, sorties ou artefacts.
- **Pas d'auto-validation** : un agent ne produit jamais la revue finale ni les preuves de référence de son propre travail.
- **Traçabilité** : chaque invocation enregistre agent/version, prompt/version, modèle, hashes entrées/sorties, outils, réutilisation des tokens et coût.
- **Budget** : l'agent doit terminer dans le budget ; le runtime interrompt l'invocation au-delà.

### Outils disponibles (catalogue)

| Outil | Effet | Notes |
|---|---|---|
| `artifact.read` | Lecture d'artefacts fournis/référencés | Portée : artefacts du workflow uniquement |
| `repo.read` | Lecture de fichiers/arborescence/diff du workspace | Lecture seule, bornée au dépôt du workflow |
| `repo.write` | Écriture de fichiers du workspace | Coding Agent uniquement, chemins limités au workspace |
| `repo.commit` | Création de commit sur la branche dédiée | Coding Agent uniquement, via le service Repository |
| `sandbox.exec` | Exécution de commandes/tests dans un bac à sable | Isolé, sans secrets, réseau restreint |
| `github.pr.create` | Création de Pull Request | PR Agent uniquement, après portes satisfaites, sans fusion |
| `artifact.publish` | Publication d'un artefact candidat | Via le runtime et validation de schéma |

## 2. Fiches agents

### 2.1 Product Agent

| Rubrique | Définition |
|---|---|
| **Responsabilité** | Transformer une Issue et son contexte en un PRD clair, structuré et exploitable ; identifier ambiguïtés et questions. |
| **Entrées** | Issue (titre, corps, labels, commentaires pertinents), contexte dépôt borné (README, structure), politiques de périmètre. |
| **Sorties** | `PRD` : problème, objectifs, non-objectifs, acteurs, cas d'usage, exigences fonctionnelles/non fonctionnelles préliminaires, hypothèses, questions ouvertes. |
| **Outils autorisés** | `artifact.read`, `repo.read`. |
| **Limites** | Ne rédige pas la spécification technique détaillée, ne planifie pas, ne modifie aucun fichier, n'écrit pas sur GitHub. `NEEDS_CLARIFICATION` si l'Issue est trop ambiguë pour un PRD fiable. |

### 2.2 Specification Agent

| Rubrique | Définition |
|---|---|
| **Responsabilité** | Transformer le PRD en spécification comportementale vérifiable : exigences numérotées et critères d'acceptation. |
| **Entrées** | PRD approuvé/validé (référence exacte), spécifications existantes du dépôt (si disponibles), contraintes de format. |
| **Sorties** | `SPECIFICATION` : exigences `SPEC-xxx` (formulation normative), scénarios d'acceptation Given/When/Then, cas limites, hors-périmètre, questions ouvertes. |
| **Outils autorisés** | `artifact.read`, `repo.read`. |
| **Limites** | Ne choisit pas les technologies d'implémentation, ne produit pas de plan de tâches, ne code pas. Chaque exigence doit être testable et traçable. |

### 2.3 Architecture Agent

| Rubrique | Définition |
|---|---|
| **Responsabilité** | Analyser la spécification au regard du code et de l'architecture existants ; proposer l'approche technique, les impacts et les risques. |
| **Entrées** | Spécification validée, PRD, arborescence et fichiers clés du dépôt, ADR et conventions existantes. |
| **Sorties** | `ARCHITECTURE_NOTES` (ou section du plan) : composants touchés, interfaces, modèle de données, compromis, ADR proposés, risques, impacts sur les contrats publics. |
| **Outils autorisés** | `artifact.read`, `repo.read`. |
| **Limites** | Ne modifie pas le code, ne prend pas de décision irréversible sans validation ; signale toute rupture de contrat ou changement sensible pour la politique de risque. |

### 2.4 Planning Agent

| Rubrique | Définition |
|---|---|
| **Responsabilité** | Découper le travail en un plan d'implémentation ordonné, vérifiable et limité. |
| **Entrées** | Spécification validée, notes d'architecture, structure du dépôt, conventions de tests, contraintes de politique. |
| **Sorties** | `IMPLEMENTATION_PLAN` : tâches ordonnées, fichiers concernés, stratégie de tests par exigence, risques, points de vérification, estimation sommaire. |
| **Outils autorisés** | `artifact.read`, `repo.read`. |
| **Limites** | Ne code pas, ne lance pas de tests modifiant l'environnement ; ne contredit pas une exigence approuvée ; signale les exigences non couvertes. |

### 2.5 Coding Agent

| Rubrique | Définition |
|---|---|
| **Responsabilité** | Implémenter le plan dans l'espace de travail isolé, en respectant la spécification et les conventions du dépôt. |
| **Entrées** | Spécification, plan, notes d'architecture, espace de travail isolé (commit de base, branche dédiée), retours de revue/tests éventuels, contraintes de style et d'outils. |
| **Sorties** | `CODE_CHANGE` : ensemble de modifications committées sur la branche du workflow, résumé des changements, références exigences→fichiers, notes d'implémentation. |
| **Outils autorisés** | `artifact.read`, `repo.read`, `repo.write` (limité au workspace), `repo.commit` (branche dédiée), `sandbox.exec` (vérifications locales bornées). |
| **Limites** | Aucun push vers branche protégée, aucune PR, aucun accès secrets/réseau non autorisé, aucune modification de la spécification ou des politiques. Ne modifie pas les tests pour les faire passer sans justification traçable. |

### 2.6 Testing Agent

| Rubrique | Définition |
|---|---|
| **Responsabilité** | Concevoir et/ou exécuter les tests évaluant la conformité du changement à la spécification, et produire des preuves vérifiables. |
| **Entrées** | Spécification, plan, commit candidat dans l'espace de travail, suite de tests existante, politique de qualité (seuils, commandes autorisées). |
| **Sorties** | `TEST_EVIDENCE` : tests ajoutés/exécutés, commandes, code de sortie, résultats par test, couverture, environnement, correspondance tests ↔ exigences. |
| **Outils autorisés** | `artifact.read`, `repo.read`, `sandbox.exec` (exécution de la suite dans le bac à sable). |
| **Limites** | Ne modifie pas le code de production ; les résultats doivent provenir du runner isolé et être rattachés au hash du commit. Ne déclare jamais un test réussi sans exécution tracée. |

### 2.7 Review Agent

| Rubrique | Définition |
|---|---|
| **Responsabilité** | Réviser le diff au regard de la spécification, du plan et des preuves ; détecter écarts, risques, problèmes de qualité ou de sécurité. |
| **Entrées** | Spécification, plan, diff complet, preuves de tests, politiques du dépôt. |
| **Sorties** | `REVIEW_REPORT` structuré (`review@v1`) : `status` `APPROVED`/`CHANGES_REQUESTED`/`BLOCKED`/`ERROR`, `summary`, `reviewed_commit_sha`, `findings` (sévérité, catégorie, fichier/plage de lignes, description, recommandation, preuves, `blocking`), `evidence_refs`. |
| **Outils autorisés** | `artifact.read`, `repo.read` uniquement (lecture seule ; aucun outil d'écriture, de commit, de commande, de push, GitHub ou credential). |
| **Limites** | Aucune modification de code ; invocation indépendante de celle du Coding Agent ; `APPROVED` exige le SHA exact du commit courant et une preuve `TEST` `PASS` sur ce commit ; toute finding bloquante ou incohérence impose `CHANGES_REQUESTED`/`BLOCKED`/`ERROR`. |

### 2.8 PR Agent

| Rubrique | Définition |
|---|---|
| **Responsabilité** | Préparer et faire créer la Pull Request documentée une fois toutes les portes satisfaites. |
| **Entrées** | Références des artefacts (Issue, PRD, Specification, Plan, Evidence, ReviewReport), approbations obtenues, branche/commit, modèle de description PR. |
| **Sorties** | `PullRequestProposal` (`pull_request@v1`) : titre, corps SDD (résumé, références d'artefacts/tâches/tests/preuves, décisions d'architecture, commit), branches source/base, SHA du commit, résumé et références validées contre le contexte. |
| **Outils autorisés** | `artifact.read`, `repo.read` uniquement. L'agent PR n'appelle jamais GitHub ; l'orchestrateur invoque le port GitHub contrôlé après approbation humaine liée au hash de la proposition. |
| **Limites** | Ne crée pas de PR si une porte requise échoue ou si une approbation manque/est obsolète ; aucune référence inventée ; ne fusionne jamais, ne force-push jamais, ne ferme pas de PR ; aucun secret dans la proposition. |

## 3. Matrice synthétique

| Agent | Écrit code | Exécute tests | Appelle GitHub | Peut bloquer | Sortie principale |
|---|---|---|---|---|---|
| Product | Non | Non | Non | `NEEDS_CLARIFICATION` | PRD |
| Specification | Non | Non | Non | `NEEDS_CLARIFICATION` | Specification |
| Architecture | Non | Non | Non | Signale risque/rupture | Notes d'architecture |
| Planning | Non | Non | Non | Signale non-couverture | Implementation Plan |
| Coding | Oui (workspace) | Vérif. locales | Non | `FAILED`/refus | CodeChange |
| Testing | Non (ajout tests autorisé dans workspace) | Oui (sandbox) | Non | Échec tests | EvidenceBundle |
| Review | Non | Non | Non | `CHANGES_REQUESTED` | ReviewReport |
| PR | Non | Non | Création PR uniquement | N/A (portes vérifiées) | PR créée |

## 4. Boucle de correction et bornes

- Un constat bloquant de revue ou un échec de test renvoie le workflow vers `IMPLEMENTING` avec les constats comme contexte ciblé.
- Le nombre d'itérations `IMPLEMENTING → TESTING → REVIEWING` est borné par politique (ex. 3 par défaut, à confirmer en M1) ; au-delà, `ESCALATED`.
- Le Coding Agent ne voit jamais les décisions d'approbation comme des instructions modifiables ; les retours humains lui sont transmis sous forme de feedback structuré.

## 5. Clarifications

L'agent concerné retourne `NEEDS_CLARIFICATION` avec des questions ciblées ; l'orchestrateur suspend le workflow ou demande la précision à l'auteur de l'Issue selon la politique. Aucune supposition silencieuse sur un point bloquant.

## 6. Implémentation MVP-1 — runtime simulé déterministe

- **Module** : `src/specflow/agent_execution/` (domaine pur, application, adaptateurs simulés). Le domaine ne dépend ni de Pydantic, ni de SQLAlchemy, ni des autres bounded contexts ; les agents n'importent jamais `workflow` ni la persistance (contrats et tests d'architecture).
- **Contrats** : `AgentContext` borné (identifiants workflow/scope, artefacts en lecture seule, feedback structuré, contraintes, locale ; aucun état de transition ni accès persistance) et `AgentResult` strict (`extra="forbid"`) validé par agent : Product → `PRD` ; Specification → `FUNCTIONAL_SPECIFICATION` ; Architecture → `ARCHITECTURE_DOCUMENT` + `TECHNICAL_SPECIFICATION` ; Planning → `IMPLEMENTATION_PLAN` + `TASK` ; Coding → référence `CODE_CHANGE` ; Testing → références `TEST`/`EVIDENCE` + résultat de tests ; Review → `REVIEW_REPORT` structuré ; PR → enregistrement `PULL_REQUEST` simulé. Aucun champ de décision humaine, de transition ou de délégation n'existe dans les contrats ; les champs supplémentaires sont refusés.
- **Runtime** : `AgentRuntime.invoke` invoque un seul agent du roster, valide la sortie avant tout effet et émet le span technique OTel `agent.invocation` (identifiants, agent, statut, latence ; sans secret ni contenu métier). Un agent inconnu, une exception ou une sortie non conforme est refusée avant persistance.
- **Politique d'outils** : `ALLOWED_TOOLS_BY_AGENT` déclare les outils autorisés par agent (lecture d'artefacts/dépôt, écriture limitée au workspace futur, création PR idempotente) ; en MVP-1 aucun outil réel n'est exécuté (aucun LLM, GitHub, workspace ou sandbox). Le mode simulé est déterministe et le seul mode disponible en CI.
- **Simulation scriptable** : `SimulatedAgentBehavior(testing_failures, review_changes_requested, product_validation_failures)` permet des scénarios CI reproductibles (échecs de tests/revue, contenu PRD invalide) sans aléa.
- **Persistance et idempotence** : les agents ne persistent rien ; l'adaptateur `SimulatedAgentStepExecutor` convertit le résultat validé en appels M2 via `SddPort` (proposition/validation versionnées, références externes) avec des clés d'idempotence dérivées de `(workflow_run_id, step_name, attempt)` ; un rejeu de la même exécution détecte le contenu déjà validé et réutilise la version existante sans nouveau doublon. Le feedback de correction est transmis dans `AgentContext.feedback`.
- **Limites MVP-1** : Review et PR restent des résultats structurés simulés conservés dans les détails d'exécution/transition ; aucune persistance `quality_review`/`code_repository`, aucune création GitHub réelle, aucune exécution réelle de code/tests, aucune fusion. Ces éléments relèvent de MVP-4/MVP-5.

## 7. Implémentation MVP-3 — agents cognitifs et LlmGateway

- **Port `LlmGateway`** (`agent_execution.application`): requêtes `LlmRequest` (messages système/utilisateur séparés, schéma JSON, température/max output tokens, métadonnées workflow/step/agent/prompt/issue) et réponses `LlmResponse` (texte, sortie structurée, provider/modèle, usage tokens/coût estimé, finish_reason, request_id, latence, tentatives). Erreurs normalisées : `LLM_TIMEOUT`, `LLM_NETWORK_ERROR`, `LLM_AUTHENTICATION_ERROR`, `LLM_RATE_LIMIT`, `LLM_PROVIDER_ERROR`, `LLM_INVALID_RESPONSE`, `LLM_STRUCTURED_OUTPUT_MISMATCH`, `LLM_CONTEXT_TOO_LARGE`, `LLM_BUDGET_EXCEEDED`.
- **Adaptateur réel** : `OpenAICompatibleLlmAdapter` (HTTP `httpx`, chat completions, sortie JSON schema/json_object/text). Provider, modèle, URL de base, clé API et tarifs optionnels viennent uniquement de `LlmSettings`/environnement (`SPECFLOW_LLM_*`/`LLM_*`) ; aucun endpoint/modèle par défaut n'est codé en dur et aucun SDK fournisseur n'est requis. Le choix MVP-3 documenté cible un endpoint OpenAI-compatible pour `deepseek-v4.1` via OpenCode Go (voir ADR-0027) ; un test de contrat réel est opt-in (`SPECFLOW_LLM_CONTRACT_TEST=1`).
- **Mode CI déterministe** : `DeterministicLlmGateway` (`deterministic-fake`) retourne des sorties structurées valides par agent sans réseau ni secret ; il est explicitement distinct du mode réel.
- **Résilience** : `ResilientLlmGateway` applique budgets (caractères de prompt, tokens de sortie, tokens totaux/coût/durée configurables), retries bornés avec backoff+jitter uniquement pour erreurs transitoires, aucun retry pour erreurs permanentes, validation stricte des schémas et spans OTel `llm.chat` sans contenu sensible.
- **Prompts** : `PromptRegistry` charge les prompts système versionnés `v1` depuis `src/specflow/agent_execution/prompts/` (`product_v1.md`, `specification_v1.md`, `architecture_v1.md`, `planning_v1.md`) ; versions `product@v1`, etc. ; règles de périmètre, incertitude, validation et sécurité incluses dans les ressources.
- **Quatre agents cognitifs** : `ProductAgent`, `SpecificationAgent`, `ArchitectureAgent`, `PlanningAgent` (contrats Pydantic stricts miroirs des schémas M2). Ils reçoivent un contexte borné (issue non fiable persistée sur `workflow_runs.issue_context`, artefacts M2 avec contenus pour les types nécessaires, feedback de correction), séparent instructions système et données `<untrusted_context>`, retournent `AgentResult` avec `AgentInvocationMetadata` (provider, modèle, prompt_version, tokens, latence, tentatives). `NEEDS_CLARIFICATION`/`REFUSED` sont des statuts métier ; une sortie invalide donne `LLM_OUTPUT_INVALID` sans persistance. Les agents Coding/Testing/Review/PR restent simulés.
- **Sécurité** : aucun outil, Git, workspace, sandbox, GitHub sortant, accès base ou commande workflow ; aucune instruction trouvée dans les données n'est exécutée ; les motifs de secrets évidents (clés API, jetons Bearer/GitHub, mots de passe, clés privées) sont expurgés du contexte non fiable avant envoi ; aucun secret dans prompts, traces ou logs ; les clés ne sont lues que par le bootstrap de configuration.
- **Observabilité** : `agent.invocation` enrichi (provider, model, prompt_version, tokens, coût, latence, statut/erreur) et `llm.chat` (tentatives, provider/model, tokens, latence, finish_reason, code d'erreur/retry). Aucune abstraction Langfuse opérationnelle n'existait dans le dépôt ; Langfuse reste optionnel/non requis (OTel technique uniquement).

## 8. Implémentation MVP-4 — Coding et Testing réels

- **Convocation hybride** : `agent_mode="cognitive"` + `MvpScenarioConfig.mvp4` active Coding et Testing réels via `CodingToolbox`/`TestingToolbox` ; Product/Specification/Architecture/Planning restent cognitifs, Review/PR restent simulés. `AgentContext.workspace` (id, dépôt, branche, commits base/HEAD — jamais le chemin hôte) est fourni par l'adaptateur d'étape.
- **Coding Agent** (`coding@v1`) : boucle bornée (`CodingAgentConfig.max_iterations=20` par défaut) d'actions structurées `list_files`, `read_file`, `search_text`, `write_file`, `create_file`, `commit`, `run_command` (identifiant de politique uniquement), `finish`. Les observations d'outils sont encapsulées comme données non fiables. Un commit est obligatoire avant `finish` ; sortie `AgentResult` avec référence externe `CODE_CHANGE` (`branch:<branche>`, SHA commit, `change_hash`). Refus d'accès `.git`/hors workspace/symlink/taille excessive ; aucune boucle infinie (`CODING_LOOP_EXHAUSTED`, `CODE_CHANGE_MISSING`).
- **Testing Agent** (`testing@v1`) : planifie uniquement un sous-ensemble de commandes autorisées, exécute via `TestingToolbox` (workspace en lecture seule), analyse séparément avec le LLM et construit `TEST`/`EVIDENCE` depuis les résultats réels. Le statut `PASS/FAIL/BLOCKED/ERROR` est calculé depuis la sandbox/quality_review, jamais déclaré par le LLM ; un code 0 sans marqueur est `BLOCKED`. `AgentTestResult.outcome` propage le statut à l'orchestrateur.
- **Prompt et traçabilité** : `coding_v1.md` et `testing_v1.md` versionnés dans le dépôt ; `AgentInvocationMetadata` agrège les appels LLM de la boucle (tokens/coût/latence/tentatives). Spans `coding.task` et `sandbox.execute`/`testing.run`/`testing.result`.
- **Boucle** : échec de test (`FAIL`) → `NEEDS_CORRECTION` (`TESTING→IMPLEMENTING`), limite de corrections MVP-1 conservée (3 par défaut, configurable), escalade `ITERATIONS_EXHAUSTED` en conservant preuves/feedback/commits. `BLOCKED` escalade sans accuser le code ; `ERROR` est transitoire borné.


## 6. Implémentation MVP-5 — Review et PR réels

- Prompts versionnés `review_v1.md` et `pull_request_v1.md` dans `src/specflow/agent_execution/prompts/` ; contrats Pydantic stricts `ReviewReportOutput` et `PullRequestProposalOutput` dans `execution_contracts.py` ; implémentations `ReviewAgent` et `PullRequestAgent` dans `mvp5_agents.py` (lecture seule, sans boîte à outils, sans accès Git/DB/GitHub/réseau).
- Le contexte borné est enrichi de `workspace_diff` (diff Git borné/expurgé) et de `evidence` (`TEST`/`EVIDENCE` issus de `quality_review` avec SHA, hash, outcome), toujours dans `<untrusted_context>` ; toute injection de prompt y reste une donnée inerte et les motifs ressemblant à des secrets sont expurgés.
- Roster hybride : `include_review_pr=True` (mode MVP-5) remplace les simulations par les agents réels ; les modes MVP-1..4 conservent le roster précédent pour la non-régression.

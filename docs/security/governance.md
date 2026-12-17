# Gouvernance

La gouvernance définit **qui peut faire quoi, sous quelles règles et avec quelles preuves**. Elle est portée par le module `governance` (politiques versionnées, évaluation, audit) et appliquée par l'orchestrateur et le runtime d'agents.

## 1. Rôles humains

| Rôle | Périmètre | Peut | Ne peut pas |
|---|---|---|---|
| **Auteur d'Issue** | Issue / dépôt | Décrire le besoin, répondre aux clarifications | Approuver un artefact, modifier politiques |
| **Approbateur** | Dépôt / équipe | Approuver ou rejeter spécifications, plans, PR ; demander révision ; déroger à une porte si autorisé | Modifier politiques, fusionner (sauf s'il est aussi mainteneur) |
| **Mainteneur** | Dépôt | Configurer dépôts, politiques de risque, portes qualité ; fusionner les PR ; gérer les approbateurs | Modifier le journal d'audit |
| **Opérateur plateforme** | Plateforme | Surveiller, annuler, escalader, gérer budgets, fournisseurs LLM, secrets, versions de prompts | Approuver à la place d'un approbateur (sauf rôle combiné explicite) |
| **Auditeur** | Lecture | Consulter artefacts, décisions, audit, traces | Toute action d'écriture |

- **Agents** : ce ne sont pas des acteurs de gouvernance. Aucun agent ne peut approuver, fusionner, modifier une politique ou élever ses propres privilèges.
- **Séparation des rôles** : pour les changements à risque élevé, la politique peut imposer `four-eyes` (approbateur ≠ auteur de la proposition / de la demande). L'auto-approbation est refusée lorsqu'elle est exigée.
- **Authentification** : les humains sont authentifiés par un fournisseur d'identité externe (OIDC ou GitHub) ; les autorisations sont vérifiées côté serveur à chaque commande.

## 2. Modèle de politique

Une `Policy` est un document **versionné, immuable après publication**, applicable par :
- plateforme (règles globales non négociables : pas de fusion, pas de secrets dans les prompts, isolation) ;
- dépôt (chemins sensibles, portes qualité, seuils, approbations requises, fournisseurs autorisés).

Sections d'une politique :

| Section | Contenu |
|---|---|
| `tools` | Liste blanche d'outils et de portées par agent |
| `risk` | Règles de classification du risque (chemins, taille, ruptures, labels, mots-clés) |
| `gates` | Portes d'approbation et conditions de déclenchement ; portes qualité et seuils |
| `budgets` | Plafonds tokens/coût/durée, nombre max de tentatives et d'itérations |
| `data` | Classification des données, fournisseurs/modèles autorisés, destinations réseau |
| `approvals` | Rôles autorisés par porte, `four-eyes`, échéances, dérogations |
| `retention` | Durées de rétention des workspaces, artefacts, logs |

**Cycle de vie** : `DRAFT → REVIEW → PUBLISHED (immuable) → SUPERSEDED`. Publication par un mainteneur ou opérateur autorisé, auditée. Chaque `PolicyDecision` référence la version de politique évaluée ; une décision ne peut pas être rejouée avec une politique plus récente sans nouvelle évaluation.

## 3. Classification du risque

Le `RiskClassifier` combine des facteurs pondérés pour produire un `RiskLevel` (`LOW`, `MEDIUM`, `HIGH`, `CRITICAL`) :

| Facteur | Exemples | Effet |
|---|---|---|
| Chemins touchés | `auth/**`, `.github/workflows/**`, `migrations/**`, fichiers de secrets, IaC, dépendances | Élève le risque |
| Rupture de contrat | API publique, schéma de données, configuration déployée, format d'événement | `HIGH` minimum, déclenche considération d'ADR |
| Taille du changement | Nombre de fichiers/lignes au-delà de seuils du dépôt | Élève le risque |
| Nature du changement | Ajout vs modification vs suppression ; refactoring vs fonctionnel | Modère ou élève |
| Résultats qualité | Échec de tests, constats bloquants, couverture insuffisante, dérogation demandée | Élève le risque / exige approbation |
| Incertitude de l'agent | `confidence: LOW`, clarification requise, ambiguïté de spécification | Élève le risque ou suspend |
| Sensibilité issue | Label sécurité, CVE, incident | `HIGH`/`CRITICAL` |
| Budget | Proche ou au-delà du plafond | Escalade |

Les seuils par défaut sont un point à arbitrer (OQ-05) ; les valeurs ci-dessus sont des exemples, pas une norme.

## 4. Portes d'approbation humaine

| Porte (`Gate`) | Objet évalué | Déclenchement | Par défaut |
|---|---|---|---|
| `SPEC` | Spécification (hash) | Politique : ambiguïté, portée large, exigences non testables, ou toujours si le dépôt le demande | Conditionnelle |
| `PLAN` | Plan d'implémentation (hash) | Changement sensible/architectural, rupture de contrat, risque HIGH/CRITICAL | Conditionnelle |
| `PR` | Manifeste du changement : diff + preuves + revue + spécification/plan référencés | Avant toute création de PR ; **obligatoire par défaut** pour HIGH/CRITICAL, et recommandé pour MEDIUM | Conditionnelle (par politique) |
| `WAIVER` | Dérogation à une porte qualité échouée | Toute dérogation | Obligatoire |
| `ESCALATION` | Reprise après `ESCALATED` (nouveau budget, reprise, abandon) | Toute sortie d'escalade | Obligatoire |

Règles :
- Toute approbation est **liée au hash exact** de l'artefact ou du manifeste ; toute modification l'invalide.
- Une demande a une **échéance** (configurable par porte) ; expiration → escalade (T32).
- Une approbation non consommée peut être **révoquée** par son auteur ou un mainteneur ; révocation avant consommation → escalade.
- Un rejet transmet un **motif** et renvoie le workflow à l'étape de révision appropriée.
- **Fusion** : jamais dans SpecFlow, toujours par un mainteneur sur GitHub.
- **Dérogation** : décision humaine motivée, enregistrée comme `Waiver`, comptabilisée dans les signaux qualité et visible dans la PR.

## 5. Politiques d'outils par agent (par défaut)

| Agent | `artifact.read` | `repo.read` | `repo.write` | `repo.commit` | `sandbox.exec` | `github.pr.create` |
|---|---|---|---|---|---|---|
| Product | ✅ | ✅ (borné) | ❌ | ❌ | ❌ | ❌ |
| Specification | ✅ | ✅ (borné) | ❌ | ❌ | ❌ | ❌ |
| Architecture | ✅ | ✅ | ❌ | ❌ | ❌ | ❌ |
| Planning | ✅ | ✅ | ❌ | ❌ | ❌ | ❌ |
| Coding | ✅ | ✅ | ✅ (workspace) | ✅ (branche dédiée) | ✅ (vérif. locales) | ❌ |
| Testing | ✅ | ✅ | ✅ (tests uniquement) | ✅ (branche dédiée) | ✅ (suite de tests) | ❌ |
| Review | ✅ | ✅ | ❌ | ❌ | ❌ | ❌ |
| PR | ✅ | ❌ | ❌ | ❌ | ❌ | ✅ (idempotent, portes vérifiées) |

Toute case ❌ est refusée par le runtime avant exécution et auditée. Toute extension doit passer par une nouvelle version de politique et une validation humaine de gouvernance.

## 6. Opérations sensibles et garde-fous

| Opération | Décision par défaut | Trace |
|---|---|---|
| Écriture fichier hors workspace | Refus | `ToolPolicyViolation` |
| Push branche protégée / fusion / force-push | Impossible par permissions | Audit |
| Installation de dépendance | Selon politique ; sinon refus ou approbation | `PolicyDecision` |
| Accès réseau sortant | Destinations autorisées uniquement | Journal sandbox |
| Lecture de secret par agent ou LLM | Refus par conception | Audit |
| Création de PR | Portes qualité + approbation `PR` si requise | `PullRequestCreated` + audit |
| Modification de politique ou de prompt | Rôle autorisé + versionnement | Audit |
| Nouveau fournisseur LLM / modèle | Validation gouvernance + évaluation | Décision versionnée |
| Changement de seuil de risque/budget | Mainteneur, versionné | Audit |

## 7. Escalade et reprise

L'escalade (`ESCALATED`) est atteinte en cas de : budget épuisé, itérations maximales atteintes, approbation expirée/révocation, ambiguïté majeure, ou règle `PolicyEscalation`. Un humain autorisé choisit alors :
- **Reprendre l'implémentation** (`ResumeRequested`), éventuellement avec budget ajusté ou dérogation ;
- **Replanifier** (`ReplanRequested`) avec feedback ;
- **Abandonner** (`Failed`) ou **annuler** (`Cancelled`).

Chaque décision d'escalade est liée à l'identité de l'humain, au motif et à la version de politique ; une escalade ne contourne jamais une porte qualité sans `Waiver` explicite.

## 8. Gouvernance des prompts, modèles et fournisseurs

- **Prompts versionnés** et immuables ; un changement est un nouveau version déployé par configuration, associé à son évaluation (jeu de référence) avant activation.
- **Modèles/fournisseurs** : liste autorisée par classification de données ; tout ajout passe par une revue de gouvernance et une évaluation de qualité. Données classifiées sensibles → fournisseur approuvé uniquement.
- **Traçabilité** : chaque invocation porte `prompt_version`, `agent_version`, `model`, `provider`, permettant d'auditer et de comparer.
- **Pas d'auto-modification** : aucun agent ne modifie prompts, politiques ou configurations d'infrastructure.

## 9. Audit et conformité

- **Quoi** : commandes, transitions, décisions de politique, approbations, appels d'outils (autorisés/refusés), opérations GitHub, résolutions de secrets (sans valeur), changements de politique/prompt.
- **Comment** : journal append-only chaîné par hash, entrées horodatées avec acteur et sujet, vérification d'intégrité périodique.
- **Qui peut lire** : auditeurs, mainteneurs, opérateurs (selon périmètre).
- **Rétention** : à définir selon exigences de conformité (OQ-06) ; le journal d'audit a une durée supérieure aux logs applicatifs.

## 10. Principes de gouvernance en synthèse

1. Les garde-fous sont **techniques** (permissions, runtime, isolation), pas seulement procéduraux.
2. Toute exception est **humaine, motivée, tracée et limitée**.
3. Toute politique est **versionnée** et toute décision **reproductible**.
4. L'humain reste **propriétaire de la fusion** et **décideur final** des risques élevés.
5. Le principe **fail closed** s'applique à toute opération sensible en cas d'incertitude ou d'indisponibilité d'une politique.

# Spec Delta — Specification Management (MVP)

## ADDED Requirements

### Requirement: Mapping des sorties des agents vers les artefacts M2 et références externes
Le moteur SDD SHALL fournir un mapping normatif entre les sorties des 8 agents et les artefacts M2 ou références externes existantes, sans modifier les types d'artefacts, schémas ou contrats M2 existants.

#### Scenario: Mapping normatif par agent
- **WHEN** le résultat d'un agent du MVP est publié
- **THEN** le mapping appliqué est : Product → `PRD` ; Specification → `FUNCTIONAL_SPECIFICATION` ; Architecture → `ARCHITECTURE_DOCUMENT` et `TECHNICAL_SPECIFICATION` ; Planning → `IMPLEMENTATION_PLAN` et `TASK` ; Coding → référence externe `CODE_CHANGE` ; Testing → références externes `TEST` et `EVIDENCE` ; Review → rapport de revue détenu par `quality_review` et référencé dans la traçabilité ; PR → enregistrement de Pull Request détenu par `code_repository` et référencé dans la traçabilité

#### Scenario: Publication d'un artefact M2 par un agent autorisé
- **WHEN** un agent autorisé propose une version d'artefact conforme à son mapping
- **THEN** l'artefact est créé ou versionné dans le scope M2 via les services applicatifs existants avec sa provenance d'agent, son hash et ses références amont

#### Scenario: Référence externe produite hors M2
- **WHEN** Coding, Testing, Review ou PR produit une sortie hors catalogue M2 (`CODE_CHANGE`, `TEST`, `EVIDENCE`, revue ou Pull Request)
- **THEN** le contexte propriétaire la persiste et M2 enregistre uniquement les références externes autorisées existantes (`CODE_CHANGE`, `TEST`, `EVIDENCE`) ou les liens de traçabilité, sans copier le contenu métier dans M2

#### Scenario: Type d'artefact hors mapping
- **WHEN** un agent tente de publier un type d'artefact qui ne correspond pas à son mapping ou à ses rôles producteurs
- **THEN** la commande est refusée sans créer de version et le refus est audité

### Requirement: Profil SDD `mvp` versionné pour une progression séquentielle
Le moteur SDD SHALL proposer un profil bâti versionné `mvp` v1, additif, qui permet la progression séquentielle `PRD → FUNCTIONAL_SPECIFICATION → TECHNICAL_SPECIFICATION / ARCHITECTURE_DOCUMENT → IMPLEMENTATION_PLAN → TASK` sans que les dépendances du profil `standard` ou des types futurs bloquent les validations intermédiaires ; les profils `minimal` et `standard` et les contrats M2 existants MUST rester inchangés.

#### Scenario: Validation intermédiaire sans type futur
- **WHEN** un scope utilise le profil `mvp` v1 et que le `PRD` ou la `FUNCTIONAL_SPECIFICATION` est validé avant que les artefacts des étapes ultérieures existent
- **THEN** la validation n'échoue pas au motif qu'un type requis d'une étape future est absent ; la version peut être promue selon les règles M2 existantes

#### Scenario: Intégrité des références amont
- **WHEN** un agent propose un artefact avec des `upstream_refs` vers les artefacts des étapes précédentes
- **THEN** M2 vérifie l'existence, le scope, la version et le hash de ces références selon les règles existantes et rejette les références invalides ou cycliques

#### Scenario: Chaîne complète vérifiée avant Pull Request
- **WHEN** le workflow s'apprête à créer une Pull Request ou à évaluer la porte finale
- **THEN** la complétude et la cohérence de la chaîne `PRD → FUNCTIONAL_SPECIFICATION → TECHNICAL_SPECIFICATION / ARCHITECTURE_DOCUMENT → IMPLEMENTATION_PLAN → TASK` sont vérifiées via les requêtes M2 et les gardes du workflow, et l'absence d'un maillon bloque la poursuite

#### Scenario: Profils existants non modifiés
- **WHEN** le profil `mvp` v1 est ajouté
- **THEN** les profils `minimal`, `standard` et les commandes/schémas M2 existants conservent leur comportement et leurs tests de non-régression restent verts

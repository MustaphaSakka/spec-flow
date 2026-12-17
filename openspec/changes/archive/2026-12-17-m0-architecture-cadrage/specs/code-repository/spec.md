# Spec Delta — Code Repository

## Purpose

Encadrer l'interaction avec GitHub et les dépôts de code : accès en moindre privilège, espaces de travail isolés, branches traçables, Pull Requests contrôlées et interdiction de toute fusion automatique.

## ADDED Requirements

### Requirement: Accès GitHub en moindre privilège
L'intégration GitHub SHALL utiliser une GitHub App installée sur les dépôts explicitement autorisés avec des jetons d'installation à durée limitée et des permissions minimales ; les jetons à portée personnelle MUST NOT être le mode par défaut.

#### Scenario: Jeton d'installation limité
- **WHEN** l'adaptateur GitHub doit créer une branche ou une Pull Request
- **THEN** il utilise un jeton d'installation limité au dépôt ciblé et aux permissions nécessaires à cette opération

#### Scenario: Dépôt hors périmètre
- **WHEN** une opération cible un dépôt non couvert par l'installation ou la configuration du workflow
- **THEN** l'opération est refusée et journalisée

### Requirement: Espace de travail isolé par exécution
Chaque workflow SHALL disposer d'un espace de travail Git éphémère et isolé, créé à partir du commit de référence configuré ; aucune écriture MUST être effectuée sur la branche par défaut ou une branche protégée.

#### Scenario: Création de l'espace de travail
- **WHEN** le Coding Agent démarre son travail
- **THEN** un espace de travail isolé est créé avec une branche dédiée dérivée du commit de référence et détruit après la rétention définie

#### Scenario: Tentative d'écriture sur une branche protégée
- **WHEN** une commande tente de pousser directement sur la branche par défaut
- **THEN** l'opération est refusée par la politique et la branche distante reste inchangée

### Requirement: Commits et branches traçables
Les branches et commits produits par SpecFlow SHALL porter des références au workflow et aux artefacts SDD, permettant de relier chaque changement de code à sa spécification et à son plan.

#### Scenario: Commit du Coding Agent
- **WHEN** le Coding Agent enregistre ses modifications
- **THEN** le commit contient les références du workflow, de la spécification et du plan, et la branche suit une convention de nommage identifiable

### Requirement: Création de Pull Request encadrée
La Pull Request SHALL être créée uniquement par l'adaptateur GitHub après validation des portes requises, avec une description contenant les liens vers les artefacts SDD, les preuves de tests et les approbations obtenues.

#### Scenario: Création après portes satisfaites
- **WHEN** toutes les portes de qualité et d'approbation requises sont satisfaites
- **THEN** la Pull Request est créée sur le dépôt cible avec la description SDD complète

#### Scenario: Porte non satisfaite
- **WHEN** une porte qualité ou une approbation requise manque ou est expirée
- **THEN** aucune Pull Request n'est créée

### Requirement: Aucune fusion automatique
Le système SHALL NOT fusionner, approuver formellement ni fermer une Pull Request à la place d'un humain ; la fusion MUST rester une action humaine hors du périmètre de SpecFlow.

#### Scenario: Tentative de fusion
- **WHEN** un composant ou agent tente une opération de fusion sur GitHub
- **THEN** l'opération est impossible car absente des permissions accordées et toute tentative est auditée

### Requirement: Opérations GitHub idempotentes
Les création de branche, de commit ou de Pull Request SHALL être idempotentes ou réconciliables : une nouvelle tentative après incertitude MUST détecter l'opération déjà réalisée au lieu d'en créer une seconde.

#### Scenario: Nouvelle tentative de création de PR
- **WHEN** la création de PR est réessayée après un timeout alors que la PR existe déjà pour la branche du workflow
- **THEN** l'adaptateur retrouve et retourne la Pull Request existante sans en créer une nouvelle

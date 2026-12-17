# Spec Delta — Specification Management

## Purpose

Gérer la chaîne documentaire Spec-Driven Development, de l'Issue à la Pull Request, sous forme d'artefacts structurés, versionnés, immuables et traçables entre eux.

## ADDED Requirements

### Requirement: Chaîne documentaire SDD
Le système SHALL matérialiser la chaîne `Issue → PRD → Specification → Implementation Plan → Code → Tests → Evidence → Pull Request` ; chaque maillon MUST référencer la version exacte du maillon amont dont il dérive.

#### Scenario: Génération du PRD
- **WHEN** le Product Agent produit un PRD à partir d'une Issue
- **THEN** le PRD est enregistré avec le lien vers l'Issue source et sa version de référence

#### Scenario: Plan d'implémentation lié
- **WHEN** le Planning Agent produit un Implementation Plan
- **THEN** le plan référence le hash de la version approuvée de la Specification dont il dépend

### Requirement: Artefacts versionnés et immuables
Tout artefact SDD SHALL être immuable après création ; toute modification MUST produire une nouvelle version avec un hash de contenu distinct et un lien vers la version remplacée.

#### Scenario: Révision d'une spécification
- **WHEN** une spécification doit être modifiée après son enregistrement
- **THEN** une nouvelle version est créée avec un nouveau hash et une référence `supersedes` vers la précédente, sans altérer l'ancienne version

#### Scenario: Contenu identique
- **WHEN** une nouvelle version proposée est identique au contenu déjà enregistré
- **THEN** aucune nouvelle version n'est créée et la version existante est réutilisée

### Requirement: Validation des artefacts
Avant de pouvoir alimenter une étape aval ou être approuvé, un artefact SHALL être validé selon le schéma de son type et les règles de complétude ; un artefact invalide MUST être marqué comme tel et ne pas progresser.

#### Scenario: Spécification incomplète
- **WHEN** une spécification ne contient aucune exigence ou aucun critère d'acceptation
- **THEN** la validation échoue, l'artefact reste au statut brouillon et aucun plan d'implémentation ne peut être généré à partir de lui

#### Scenario: Artefact valide promu
- **WHEN** un artefact passe toutes les validations requises
- **THEN** il est marqué comme prêt pour l'étape suivante ou l'approbation selon la politique

### Requirement: Traçabilité bidirectionnelle
Le système SHALL relier chaque exigence d'une spécification approuvée à ses tâches d'implémentation, aux modifications de code et aux preuves de tests correspondantes ; toute exigence non couverte MUST être signalée.

#### Scenario: Exigence non couverte
- **WHEN** une exigence approuvée ne référence aucune tâche ou aucun test lors de l'étape de qualité
- **THEN** un écart de traçabilité est signalé dans le rapport de qualité et bloque la porte qualité associée

#### Scenario: Remontée depuis la PR
- **WHEN** une Pull Request est créée
- **THEN** sa description permet de retrouver le workflow, la spécification approuvée, le plan, le commit et les preuves de tests dont elle est issue

### Requirement: Provenance des artefacts
Tout artefact SHALL porter des métadonnées de provenance indiquant s'il a été produit par un agent ou un humain, l'identifiant de l'exécution, la version de l'agent et du prompt, le modèle le cas échéant, et l'horodatage.

#### Scenario: Artifact généré par un agent
- **WHEN** un artefact est produit par le Specification Agent
- **THEN** ses métadonnées identifient l'agent, sa version, la version du prompt, le modèle et l'identifiant de l'invocation

### Requirement: Invalidation des validations en aval
Lorsqu'une nouvelle version d'un artefact approuvé est créée, toute approbation et toute sortie aval fondées sur la version précédente SHALL être marquées comme obsolètes et MUST être réévaluées ou régénérées.

#### Scenario: Modification après approbation
- **WHEN** une spécification approuvée est remplacée par une nouvelle version pendant l'exécution d'un workflow
- **THEN** l'approbation antérieure devient invalide et le workflow rebrousse chemin vers la validation requise pour la nouvelle version

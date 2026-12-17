# Spec Delta — Quality Review

## Purpose

Collecter des preuves de qualité vérifiables (tests exécutés, revue de code, traçabilité des exigences) et appliquer des portes qualité bloquantes avant toute Pull Request.

## ADDED Requirements

### Requirement: Preuves de tests exécutées et vérifiables
Le système SHALL produire des preuves de tests issues d'une exécution réelle dans l'environnement isolé, incluant au minimum la commande exécutée, le commit testé, le code de sortie, le résultat par test, les logs pertinents, la couverture lorsqu'elle est disponible et l'environnement d'exécution.

#### Scenario: Suite de tests réussie
- **WHEN** le Testing Agent exécute la suite sur le commit candidat
- **THEN** une preuve de tests est enregistrée avec le hash du commit, les commandes, les résultats et le code de sortie observé

#### Scenario: Résultat déclaré sans exécution
- **WHEN** un agent déclare des résultats de tests sans exécution tracée par le runner isolé
- **THEN** la preuve est rejetée et la porte qualité considérée comme non satisfaite

### Requirement: Revue de code structurée
Le Review Agent SHALL produire une revue structurée du diff par rapport à la spécification et au plan, composée de constats localisés (fichier, ligne, sévérité, catégorie, justification) et d'une conclusion.

#### Scenario: Constat bloquant
- **WHEN** la revue identifie un écart fonctionnel par rapport à la spécification avec une sévérité bloquante
- **THEN** le constat est enregistré avec sa localisation et la revue conclut au blocage de la porte qualité

#### Scenario: Absence de constat bloquant
- **WHEN** la revue ne relève aucun constat bloquant
- **THEN** la conclusion de revue est enregistrée comme satisfaisante et rattachée au commit évalué

### Requirement: Indépendance de l'auto-validation
Le système SHALL séparer les rôles de production et de contrôle : l'agent ou l'exécution qui a produit le code MUST NOT produire la revue finale ni les preuves de tests de référence, et un humain MUST rester seul décideur de la fusion.

#### Scenario: Revue par le producteur
- **WHEN** une revue est demandée à l'agent ayant produit les modifications
- **THEN** la revue est refusée comme non indépendante et la porte qualité reste non satisfaite

### Requirement: Portes qualité configurables
La politique du dépôt SHALL définir les portes qualité applicables (tests obligatoires, seuils de couverture, absence de constats bloquants, traçabilité complète) ; toute porte non satisfaite MUST bloquer la transition vers la création de PR sauf dérogation humaine explicite enregistrée.

#### Scenario: Porte qualité échouée
- **WHEN** un test obligatoire échoue ou un constat bloquant subsiste
- **THEN** le workflow ne passe pas à l'état de création de PR

#### Scenario: Dérogation humaine
- **WHEN** un humain autorisé accorde une dérogation explicite à une porte qualité non satisfaite
- **THEN** la dérogation, son motif et son auteur sont enregistrés et la politique décide que le workflow peut poursuivre

### Requirement: Vérification de la traçabilité des exigences
Le système SHALL vérifier que chaque exigence approuvée est couverte par au moins une tâche, un test et une preuve associée, et MUST signaler les exigences non couvertes ou les tests non reliés à une exigence.

#### Scenario: Exigence sans test
- **WHEN** une exigence approuvée n'est associée à aucun test exécuté
- **THEN** un écart de traçabilité est ajouté à la revue qualité et la porte de traçabilité échoue

### Requirement: Boucle de correction bornée
Lorsqu'une porte qualité échoue pour des corrections réalisables, l'orchestrateur SHALL renvoyer le workflow à l'étape de correction avec les constats applicables, dans la limite d'un nombre maximal d'itérations configuré au-delà duquel le workflow MUST être escaladé.

#### Scenario: Nombre maximal d'itérations atteint
- **WHEN** la boucle implémentation → test → revue dépasse le nombre maximal d'itérations configuré
- **THEN** l'orchestrateur arrête les itérations automatiques et escalade le workflow à une intervention humaine

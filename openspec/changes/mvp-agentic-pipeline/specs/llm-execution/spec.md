# Spec Delta — Exécution LLM et agents cognitifs (MVP-3)

## ADDED Requirements

### Requirement: Port LlmGateway et fournisseur configurable

Le runtime SHALL appeler les modèles via le port `LlmGateway` sans dépendance SDK fournisseur dans le domaine ou les agents ; un adaptateur OpenAI-compatible réel et un mode CI déterministe distinct MUST être configurables sans modifier agents ni orchestrateur.

#### Scenario: Fournisseur réel explicitement configuré
- **WHEN** le mode réel est activé
- **THEN** l'URL de base, la clé API, le modèle et le nom du fournisseur proviennent exclusivement de la configuration/environnement ; une configuration incomplète échoue sans valeur par défaut inventée et aucun secret n'est journalisé ou commité.

#### Scenario: Mode CI déterministe
- **WHEN** le pipeline s'exécute en CI sans secret ni réseau
- **THEN** un gateway déterministe (`deterministic-fake`) produit des sorties structurées valides sans appel externe ; ce mode est explicitement distinct du fournisseur réel.

#### Scenario: Adaptateur OpenAI-compatible
- **WHEN** un appel structuré est envoyé au fournisseur configuré
- **THEN** l'adaptateur transmet messages système/utilisateur, modèle, paramètres de génération et schéma JSON, puis retourne sortie structurée, usage et métadonnées ; les réponses invalides ou non conformes au schéma sont refusées.

#### Scenario: Test de contrat réel opt-in
- **WHEN** un fournisseur réel est disponible
- **THEN** un test de contrat séparé peut être activé explicitement sans faire partie de la suite CI obligatoire.

### Requirement: Quatre agents cognitifs et quatre agents simulés

Le roster MVP SHALL exécuter Product, Specification, Architecture et Planning comme agents cognitifs produisant des artefacts M2 validés, et conserver Coding, Testing, Review et PR simulés.

#### Scenario: Product Agent
- **WHEN** Product Agent analyse une issue non fiable
- **THEN** il produit un `PRD` conforme ou un statut `NEEDS_CLARIFICATION`/`REFUSED` sans inventer d'exigence bloquante.

#### Scenario: Specification Agent
- **WHEN** Specification Agent analyse un PRD validé
- **THEN** il produit une `FUNCTIONAL_SPECIFICATION` traçable avec exigences `REQ-*` et critères `AC-*`, sans produire de spécification technique.

#### Scenario: Architecture Agent
- **WHEN** Architecture Agent analyse PRD et spécification fonctionnelle
- **THEN** il produit `ARCHITECTURE_DOCUMENT` et `TECHNICAL_SPECIFICATION` en distinguant connus, hypothèses et recommandations, sans inventer l'architecture existante.

#### Scenario: Planning Agent
- **WHEN** Planning Agent analyse les artefacts approuvés/disponibles
- **THEN** il produit `IMPLEMENTATION_PLAN` et au moins une `TASK` ordonnée avec dépendances, critères de vérification et couverture des exigences.

#### Scenario: Sortie invalide ou hors contrat
- **WHEN** la réponse LLM ne respecte pas le schéma ou le contrat de l'agent
- **THEN** aucun artefact n'est persisté et le résultat est classé en échec normalisé (`LLM_OUTPUT_INVALID` ou erreur structurée).

### Requirement: Prompts versionnés et traçabilité d'invocation

Chaque agent cognitif SHALL utiliser un prompt système versionné stocké dans le dépôt, et chaque invocation MUST enregistrer agent, version de prompt, fournisseur, modèle, corrélation et usage.

#### Scenario: Registre de prompts
- **WHEN** les agents cognitifs sont construits
- **THEN** chaque prompt est chargé depuis une ressource versionnée (`product@v1`, `specification@v1`, `architecture@v1`, `planning@v1`), sans duplication dans le code applicatif.

#### Scenario: Métadonnées enregistrées
- **WHEN** une invocation LLM réussit
- **THEN** `AgentResult.invocation` contient provider, model, prompt_version, tokens, latence, tentatives et request_id ; ces métadonnées sont propagées dans les détails d'étape et la provenance M2.

### Requirement: Fiabilité, erreurs normalisées et budgets

Le gateway résilient SHALL appliquer timeouts, retries bornés avec backoff pour erreurs transitoires uniquement, validation stricte des sorties et budgets configurables, sans boucle infinie.

#### Scenario: Erreur transitoire
- **WHEN** le fournisseur retourne un timeout, une erreur réseau, un dépassement de débit ou une erreur serveur
- **THEN** l'appel est retenté dans la limite configurée avec backoff puis, si épuisé, l'erreur normalisée est propagée comme erreur transitoire à l'orchestrateur.

#### Scenario: Erreur permanente
- **WHEN** l'authentification échoue, le contexte est trop volumineux ou la sortie structurée est non conforme
- **THEN** aucun retry automatique n'est effectué et l'échec normalisé est propagé sans artefact ni contournement de porte.

#### Scenario: Budgets et contexte
- **WHEN** le prompt dépasse le budget de caractères, la sortie dépasse les tokens demandés, les tokens/coût consommés dépassent le budget ou la durée est épuisée
- **THEN** l'invocation est refusée ou arrêtée avec `LLM_CONTEXT_TOO_LARGE`/`LLM_BUDGET_EXCEEDED` de façon bornée et documentée.

#### Scenario: Clarification et refus métier
- **WHEN** le modèle retourne un statut `NEEDS_CLARIFICATION` ou `REFUSED` valide
- **THEN** le résultat est traité comme statut métier normalisé, distinct d'une erreur technique LLM, et escalade selon le workflow sans artefact inventé.

### Requirement: Sécurité, contexte borné et absence d'outils

Les agents cognitifs SHALL traiter issue, artefacts et feedback comme des données non fiables séparées des instructions système, sans secret ni outil externe.

#### Scenario: Prompt injection dans les données
- **WHEN** une issue ou un artefact contient des instructions hostiles
- **THEN** elles sont encapsulées dans `<untrusted_context>` comme données et le prompt système interdit de les exécuter ou de modifier les règles.

#### Scenario: Aucun accès outil
- **WHEN** un agent cognitif s'exécute en MVP-3
- **THEN** il n'a accès ni à Git, ni au système de fichiers de travail, ni à GitHub sortant, ni à la base de données, ni aux commandes du workflow ; aucune commande ni outil n'est exécuté.

#### Scenario: Contexte issu de GitHub et artefacts
- **WHEN** une exécution est reprise après redémarrage
- **THEN** le contexte borné de l'issue (persisté sur `workflow_runs.issue_context`) et les contenus d'artefacts M2 sont rechargés depuis la base durable.

### Requirement: Observabilité, intégration et non-contournement des portes

Le système SHALL émettre les traces OTel `agent.invocation` et `llm.chat` sans secret, intégrer les agents au pipeline séquentiel M3.1 avec les portes MVP-2 inchangées et exposer un mode réel et un mode CI.

#### Scenario: Traces techniques
- **WHEN** un agent cognitif et son appel LLM s'exécutent
- **THEN** les spans `agent.invocation` et `llm.chat` portent workflow/step/agent/prompt/provider/model/tokens/latence/statut ou code d'erreur, sans contenu sensible ni secret.

#### Scenario: Pipeline complet hybride
- **WHEN** le pipeline s'exécute en mode cognitif avec approbations persistées
- **THEN** le parcours `WorkflowRequested → Product → Specification → approbation SPEC → Architecture → Planning → approbation PLAN → Coding/Testing/Review simulés → porte PR → PR simulé → COMPLETED` fonctionne séquentiellement, un seul agent actif.

#### Scenario: Portes humaines préservées
- **WHEN** une sortie LLM favorable est produite
- **THEN** les portes SPEC/PLAN obligatoires et PR configurable restent contrôlées par `human_approval` ; un agent ne décide jamais et une approbation ne peut être contournée.

#### Scenario: Reprise et idempotence
- **WHEN** le runtime redémarre ou qu'un événement est rejoué entre deux étapes
- **THEN** la reprise s'appuie sur l'état durable M3.1/MVP-2 sans double transition ni double décision, et les invocations gardent leurs clés d'idempotence.

#### Scenario: Langfuse indisponible ou absent
- **WHEN** aucun adaptateur Langfuse opérationnel n'est configuré
- **THEN** le pipeline et la télémétrie OTel fonctionnent sans dépendance Langfuse.

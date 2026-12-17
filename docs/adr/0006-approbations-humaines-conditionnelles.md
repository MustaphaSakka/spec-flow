# ADR-0006 — Approbations humaines conditionnelles liées au risque et au hash

- **Statut** : Accepté (M0)
- **Date** : 2026-12-17

## Contexte

Toute validation humaine systématique à chaque étape ralentirait fortement les changements simples ; aucune validation humaine exposerait le dépôt à des changements sensibles ou erronés. Les décisions doivent être traçables, contestables et non contournables par les agents, et la fusion d'une Pull Request doit rester entre les mains d'un humain.

## Décision

- Les portes humaines sont **conditionnelles**, déterminées par une politique de risque versionnée (`PolicyEvaluator` / `RiskClassifier`) : `SPEC`, `PLAN`, `PR`, `WAIVER`, `ESCALATION`.
- Les changements sensibles (chemins critiques, ruptures de contrat, taille, échecs qualité, incertitude, seuils) exigent toujours une approbation humaine ; la porte `PR` est obligatoire par défaut pour les risques élevés et recommandée pour les risques moyens.
- Chaque demande d'approbation est **liée au hash exact** de l'artefact ou du manifeste évalué ; elle comporte un résumé de risque, la règle de politique, une échéance, et devient invalide si le contenu change, expire ou est révoquée.
- Un humain authentifié et autorisé est seul décideur ; un agent ne peut jamais approuver. La politique peut imposer la séparation des rôles (`four-eyes`).
- Un rejet renvoie le workflow à l'étape de révision avec motif ; une dérogation qualité est un `Waiver` humain motivé et tracé.
- L'orchestrateur suspend durablement le workflow en attente d'une décision ; la reprise se fait par commande idempotente.
- **La fusion de Pull Request est hors du périmètre de SpecFlow** : aucune permission, aucun flux.

## Alternatives considérées

1. **Validation humaine à chaque étape** : contrôle maximal mais friction et coût élevés, risque de « rubber stamping ».
2. **Aucune validation humaine (autonomie complète)** : inacceptable pour la sécurité, la qualité et la gouvernance ; contredit la mission.
3. **Approbation au niveau du workflow (sans hash d'artefact)** : plus simple, mais une modification après approbation contournerait la décision.
4. **Approbation par Slack/e-mail sans lien avec les artefacts** : non auditable, non liée à la version, risque de confusion.

## Conséquences

**Positives**
- Contrôle proportionné au risque ; traçabilité exacte de ce qui a été approuvé.
- Impossible pour un agent de s'auto-approuver ou de fusionner ; décisions contestables.
- La politique est ajustable par dépôt sans changer le code.

**Négatives / risques**
- La classification du risque peut être imparfaite (faux négatifs) : seuils conservateurs par défaut et revue de politique nécessaires.
- Latence accrue pour les changements qui attendent une décision humaine ; nécessite une UX claire et des notifications (phases suivantes).
- Complexité de l'invalidation/expiration/révocation à implémenter rigoureusement (état suspendu, idempotence).

## Références

- [`docs/security/governance.md`](../security/governance.md)
- [`docs/workflows/state-machine.md`](../workflows/state-machine.md)
- [`ADR-0005`](0005-artefacts-sdd-immuables.md)

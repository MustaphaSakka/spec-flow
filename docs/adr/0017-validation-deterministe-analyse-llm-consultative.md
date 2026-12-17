# ADR-0017 — Validation déterministe en première ligne, analyse sémantique LLM consultative

- **Statut** : Accepté (M2)
- **Date** : 2026-12-17

## Contexte

Les artefacts SDD peuvent être générés par des LLM et contenir des erreurs de structure, des références invalides, des contradictions ou des injections de prompt. Les décisions de conformité doivent être reproductibles, auditables et non manipulables par le contenu analysé. Le mission demande explicitement que les LLM ne soient jamais seuls responsables des décisions de conformité.

## Décision

Séparer quatre niveaux de validation :
1. **Structurelle** (déterministe) : JSON Schema, bornes, Markdown restreint, identifiants, références internes.
2. **Dépendances et profil** (déterministe) : scope, types/versions, amont approuvé/frais, cycles, types requis.
3. **Métier** (déterministe) : `ValidationRuleSet` versionnés et immuables, résultats reproductibles.
4. **Sémantique** (consultative) : via `SemanticAnalysisPort`, éventuellement un LLM, avec provenance (modèle, version de prompt, hash d'entrées). Les constats sont **advisories** : ils ne peuvent jamais à eux seuls produire `VALIDATED`/`APPROVED`. Si la politique l'exige, l'absence ou un constat non résolu produit `NEEDS_REVIEW` et une revue humaine tracée est requise.

Chaque validation produit un `ValidationReport` immuable référençant `ArtifactRef`, versions de schéma/règles/profil et hashes d'entrées. Le contenu analysé est traité comme données délimitées et non fiables.

## Alternatives considérées

1. **LLM juge unique** : rapide mais non déterministe, attaquable par prompt injection, coûteux et non reproductible ; rejeté.
2. **Validation strictement déterministe sans analyse sémantique** : sûre mais ne détecte ni ambiguïtés ni contradictions fines ; l'analyse consultative est conservée comme aide.
3. **Analyse LLM bloquante automatiquement** : transformerait une sortie probabiliste en refus/validation automatique sans humain ; rejeté.
4. **Revue humaine systématique** : coûteuse et lente ; réservée aux cas où la politique/le constat l'exige.

## Conséquences

**Positives**
- Décisions reproductibles, auditables et non contournables par le contenu.
- Aide sémantique intégrée sans dépendre d'un fournisseur LLM.
- Tests déterministes des validations, indépendants des modèles.

**Négatives / risques**
- Certaines faiblesses sémantiques peuvent passer si aucune revue humaine n'est requise par la politique.
- Coût et latence de l'analyse sémantique optionnelle ; indisponibilité à gérer (`NEEDS_REVIEW`).
- Les règles métier doivent être versionnées et maintenues.

## Références

- [`docs/architecture/sdd-engine.md`](../architecture/sdd-engine.md)
- [`ADR-0011`](0011-prompts-versionnes-sorties-structurees.md)
- [`docs/specifications/sdd-artifacts.md`](../specifications/sdd-artifacts.md)

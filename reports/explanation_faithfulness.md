# Explanation faithfulness

872 SST-2 validation sentences (0 skipped), fine-tuned DistilBERT, Integrated Gradients with 32 steps. AOPC over k = 1, 5, 10, 20, 50% of the words.

| Word ranking | Comprehensiveness (higher is better) | Sufficiency (lower is better) |
|---|---|---|
| integrated gradients | 0.357 | 0.043 |
| random | 0.081 | 0.315 |
| occlusion | 0.428 | 0.023 |

Paired differences, oriented so that positive favours IG (95% bootstrap CI over sentences):

- comprehensiveness, IG vs random (IG - random): +0.277 [+0.261, +0.294], IG better on 813 of 872 sentences
- comprehensiveness, IG vs occlusion (IG - occlusion): -0.071 [-0.084, -0.058], IG better on 294 of 872 sentences
- sufficiency, IG vs random (random - IG): +0.272 [+0.256, +0.287], IG better on 827 of 872 sentences
- sufficiency, IG vs occlusion (occlusion - IG): -0.020 [-0.030, -0.011], IG better on 334 of 872 sentences

Median IG time per explanation: 1109 ms; median |completeness gap|: 0.0020.

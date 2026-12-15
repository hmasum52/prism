| Metric | CAID | STORM | Prism |
|---|---|---|---|
| Pass rate | 4/24 (17%) | 6/24 (25%) | **15/24 (63%)** |
| Detection | 10/24 (42%) | 8/24 (33%) | **18/24 (75%)** |
| Tokens per pass | 14,576 | 8,344 | **5,998** |

Bold marks the best value in a row.

24 scenarios, one run each. Every rate is over all scenarios.
Pass rate means every check of the scenario holds. Detection means a conflict was caught by its deadline step.
Tokens per pass is total LLM tokens divided by passed scenarios, lower is better.
Mean detection lead in steps, CAID -0.27, STORM 0.00, Prism 1.17.

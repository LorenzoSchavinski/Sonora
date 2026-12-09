# medições do Sonora

Esta pasta guarda os scripts e os resultados salvos das medições do TCC2 sobre o Sonora. Cada subpasta é uma medição, com seu próprio README e sua pasta `results/`. A pasta `shared/` guarda o código usado por mais de uma ferramenta.

## resumo

| medição | o que mede | resultado principal | meta atendida? |
|---|---|---|---|
| Q1, [acurácia do planner](planner_accuracy/) | com que frequência o planner decide certo | 89/108 (82%) chamadas totalmente corretas | sim (meta 80%) |
| Q2, [resolução de catálogo](catalog_resolution/) | se as músicas sugeridas existem em algum catálogo | 285/285 (100%) faixas entregues resolvidas | sim (3 de 3 metas) |
| Q3, [ablação de perfil](profile_ablation/) | se metadados e regras reduzem os erros do perfil | q3 agrupado: normal 2.8% de afirmações erradas, sem metadados 5.4%, ingênua 6.5% | sem meta definida |
| Q4, teste com usuários | usabilidade do app (SUS) | média 91,0 com 5 participantes; ver a monografia | sem meta definida |
| Q5, [baseline de popularidade](popularity_baseline/) | se o Sonora entrega artistas mais ou menos populares que a IA sozinha | mediana do percentil: Sonora 41.2, IA sozinha 44.4 | sem meta definida |


# acurácia do planner

O planner é a parte da IA que lê a mensagem do usuário e decide o que fazer: recomendar músicas, bater papo, atualizar o perfil ou fazer uma pergunta de volta. A medição Q1 confere com que frequência ele decide certo.

## como foi rodado

36 mensagens de teste (19 em português, 17 em inglês), cada uma com a decisão esperada, repetidas 3 vezes: 108 chamadas. Uma chamada só conta como certa se a ação e todos os detalhes do pedido batem com o esperado. A meta é 80%.

## resultados

| verificação | resultado | meta |
|---|---|---|
| chamadas totalmente corretas | 89/108 (82%) | 80% |
| respostas que o sistema não conseguiu ler | 1/108 (1%) | - |

- Recomendar: acertou 86 de 87. Bater papo: 6 de 6. Atualizar perfil: 9 de 9.
- Fazer pergunta de volta: 1 caso rodado 3 vezes, errou as 3 chamadas (0/3): o planner recomendou em vez de perguntar.
- Os detalhes mais fracos foram pedir mais músicas de um artista (9/12) e excluir artistas (8/11).

## arquivos

- `cases.json`: as 36 mensagens de teste com a decisão esperada

Em `results/q1/`:

- `report.md`: relatório com os números
- `runs.jsonl`: o que o planner respondeu em cada chamada e a nota

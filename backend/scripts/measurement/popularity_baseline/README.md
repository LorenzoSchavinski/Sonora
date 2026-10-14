# baseline de popularidade

A IA (proposer) sugere músicas a partir do pedido e do perfil do usuário. A medição Q4 confere se o Sonora, com catálogo e filtros, entrega artistas mais ou menos populares do que a IA sozinha.

O percentil de popularidade diz quão conhecido é um artista: 50 significa que metade dos artistas de uma lista de referência (1000 artistas de vários gêneros) tem menos ouvintes no Last.fm do que ele.

## como foi rodado

Os mesmos 20 pedidos e perfis do Q2, com a mesma quantidade de faixas por turno, nos dois lados: o Sonora completo e a IA sozinha. Também foi feita uma comparação extra com o Gemini no chat web, só na primeira repetição.

## resultados

| lado | mediana do percentil | faixas de artistas no top 10% | faixas | artistas desconhecidos |
|---|---|---|---|---|
| Sonora | 41.2 | 4.6% | 285 | 0 |
| IA sozinha | 44.4 | 2.5% | 283 | 2 |

- Não há diferença clara entre os dois lados, e ambos ficam abaixo da mediana da referência.
- No chat web (100 faixas por lado), as medianas foram parecidas: Sonora 41.2, IA sozinha 42.0, web 41.2. Das 100 faixas do web, 90 foram achadas no Last.fm e 10 não existiam nem no Last.fm nem no Deezer.

## arquivos em `results/q4/`

- `report.md`: relatório com os números
- `llm_only.jsonl`: sugestões da IA sozinha
- `listeners.json`: ouvintes do Last.fm da referência e dos artistas comparados
- `web_report.md`: relatório da comparação com o chat web
- `web_prompts.md`: pedidos usados no chat web
- `web/`: pontuação e checagem de existência das faixas do chat web

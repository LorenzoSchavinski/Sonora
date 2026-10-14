# resolução de catálogo

Para cada pedido, a IA (proposer) sugere cerca de 27 músicas. O Sonora procura cada uma no Spotify, Deezer, YouTube e iTunes e mostra 5 ao usuário. A medição Q2 confere se as músicas sugeridas existem de verdade em algum catálogo.

## como foi rodado

20 pedidos, cada um repetido 3 vezes: 60 turnos, todos com o mesmo perfil armazenado. O relatório guardado contou 57 dos 60 turnos, porque 3 tiveram falha de provedores.

## resultados

| verificação | resultado | meta |
|---|---|---|
| faixas entregues resolvidas | 285/285 (100%) | 100% |
| sugestões encontradas | 1274/1628 (78,3%) | 70% |
| conferência manual | 86/100 | 80% |

O que aconteceu com cada sugestão:

- entregue (`delivered`): foi encontrada e mostrada ao usuário, 285.
- encontrada, mas não escolhida (`resolved_not_selected`): existe no catálogo, só não entrou nas 5 mostradas, 989.
- sem correspondência (`no_strict_match`): a busca não achou a música com o mesmo artista e título, 353.
- erro de busca (`search_error`): a busca falhou, 1.

Os 14 erros da conferência manual eram a música certa em outra versão (ao vivo, remix, acústica).

## arquivos em `results/q2/`

- `report.md`: relatório com os números
- `runs.jsonl`: o que aconteceu com cada sugestão, turno a turno
- `hand_check.md`: conferência manual das 100 faixas
- `hand_sample.json`: as 100 faixas sorteadas para a conferência

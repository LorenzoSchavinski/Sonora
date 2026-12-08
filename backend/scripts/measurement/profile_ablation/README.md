# ablação de perfil

A partir de uma playlist, a IA escreve o perfil de gosto do usuário: gêneros, instrumentos, artistas centrais e outros traços. A medição Q3 confere se dar à IA os metadados de cada faixa (gêneros, tags, país, instrumentos) e regras para não inventar reduz os erros do perfil.

Três versões foram comparadas:

- normal: o sistema de produção, com metadados e regras.
- sem metadados: mesmas regras, mas a IA recebe só título, artista e álbum.
- ingênua: sem metadados e sem regras, só o pedido de gerar o perfil.

## como foi rodado

Cada playlist foi processada 3 vezes por versão. Cada afirmação do perfil (por exemplo, "o artista é do Japão") foi dividida e julgada por outra IA, com busca na web nos casos duvidosos. Afirmação verificável é a que dá para conferir como correta, errada ou parcial; as que não dá para conferir ficam fora da conta. Errado é a parte das verificáveis que saiu errada.

- `q3`: playlist de rock e metal japonês, inteira e em três fatias por popularidade.
- `q3b`: playlist de shoegaze e dream pop japonês.
- `q3c`: playlist de black, thrash e speed metal underground.

## resultados

Afirmações erradas entre as verificáveis:

| execução | normal | sem metadados | ingênua |
|---|---|---|---|
| q3 agrupado | 14/496 (2.8%) | 22/411 (5.4%) | 29/443 (6.5%) |
| q3 middle | 7/128 (5%) | 12/109 (11%) | 12/122 (10%) |
| q3b mid | 3/88 (3%) | 1/78 (1%) | 20/159 (13%) |
| q3c mid | 1/85 (1%) | 5/75 (7%) | 6/70 (9%) |

- A versão normal errou menos na maioria dos casos. A exceção foi o q3b, em que a sem metadados errou menos.
- A versão ingênua errou mais nas três execuções.
- Limites: uma playlist por execução, só 3 repetições, poucas afirmações, e os juízes também são IAs.

## arquivos

Em `results/`, uma pasta por execução (`q3/`, `q3b/`, `q3c/`), cada uma com:

- `report.md`: relatório com os números
- `score_table.md`: pontuação das afirmações julgadas
- `list_metrics.md`: comparação das listas de gêneros, instrumentos e artistas
- `claims.jsonl`: veredito final de cada afirmação
- `claim_occurrences.jsonl`: onde cada afirmação aparece nas respostas
- `runs.jsonl`: o que a IA respondeu em cada chamada
- `hand_check.md`: conferência manual
- `tracks/`: faixas usadas na execução

Em `results/`: `q3_review.md` (revisão do dono das três execuções) e `q3_rescore.py` (recalcula as tabelas por versão).

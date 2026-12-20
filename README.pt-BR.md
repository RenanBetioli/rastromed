# RastroMED

![RastroMED: pipeline automático de recuperação — caso sintético, rastreio limitado, features de risco, priorização de caminhos, política automática e simulação de NIs e devoluções](docs/overview.svg)

### Rastreamento automático de recuperação Pix no estilo MED 2.0, sobre grafos sintéticos.

RastroMED modela o fluxo público do **MED 2.0** do Pix: o PSP pagador instaura uma Recuperação de
Valores sobre a transação raiz, o sistema rastreia as transações seguintes **além da primeira conta
recebedora**, pontua risco, prioriza **caminhos** de recuperação e envia **Notificações de Infração
(NI)** às transações com maior probabilidade de estarem no caminho de escoamento. Os PSPs
recebedores bloqueiam saldo e analisam as NIs; as devoluções são processadas **sequencialmente**,
cada uma limitada aos fundos efetivamente bloqueados e ao valor contestado ainda em aberto.

**Todas as decisões são automáticas, determinísticas e explicáveis**: nenhuma etapa de aprovação,
consentimento ou revisão humana existe no código, na API, na CLI ou na UI.

Python 3.13 apenas com biblioteca padrão, SQLite, servidor WSGI local, sem rede, sem Docker, sem
LLM/API e sem dados reais. Os cenários são sintéticos e reproduzíveis por seed. O núcleo Python não
tem dependências; a página opcional do harness (`/harness/`) embarca assets pré-construídos de
React 19 + Astryx em `harness-dist/` (Node só é necessário para reconstruir `harness-ui/`).

[English](README.md) · [Arquitetura](docs/ARCHITECTURE.md) · [Segurança](docs/SECURITY.md) · [Domínio MED 2.0](docs/MED2_0.md) · [Avaliação](evaluation/README.md) · [Harness](docs/HARNESS.md)

## O que faz

- **Cenários sintéticos**: cinco templates (`chain`, `fanout`, `pulverization`, `fast_cashout`,
  `mixed`) determinísticos por `(template, seed)`, com ground truth separado da visão de análise.
- **Rastreio**: BFS a partir da transação raiz com `MinTransactionAmount`, `HopWindow`, `MaxHops`,
  teto de candidatos e de saídas por conta; cada conta é expandida uma vez; atribuição de valores em
  ordem temporal; ciclos e a vítima são ignorados.
- **Risco aditivo 0–100**: score de conta até 90 (comportamento 55 + rede 35) e de transação até 100
  (+ centralidade no caminho), sempre com contribuições explicadas por código, pontos e detalhe.
- **Ranking de caminhos** por valor recuperável esperado (`p_root × Σ p_aceite × min(fluxo atribuído,
  saldo do recebedor)`), com top-K de caminhos e teto de NIs.
- **Política automática**: caso em `auto_notify`, `auto_monitor` ou `auto_dismiss`; caminho e
  transação em `notify` ou `skip`; motivos estruturados em toda decisão. Não há rota ou botão de
  aprovação.
- **Simulação**: aceite por `(seed, tx)` — 0.9 para contas realmente fraudulentas, 0.05 caso
  contrário; NI aceita bloqueia o valor pedido e marca o recebedor no DICT, inclusive ramos
  desconectados; NI recusada não libera nada.
- **Devoluções sequenciais**: primeiro pedido sempre ao recebedor da transação raiz; depois, na
  prioridade dos caminhos; só ramos contínuos de NIs aceitas devolvem; cada devolução é limitada ao
  saldo bloqueado e ao valor contestado restante.
- **Persistência imutável**: SQLite com gatilhos que proíbem UPDATE/DELETE em cenários, execuções,
  decisões e eventos; eventos append-only com cadeia de hash; banco 0600 em diretório 0700.
- **Interfaces**: CLI, API/UI local em `http://127.0.0.1:8767` e exportação JSON/Markdown.
- **Avaliação**: 16 casos sintéticos com seeds fixos, comparados a um baseline estilo MED 1.0 (só o
  1º recebedor) e a um oráculo guloso top-K com rótulos verdadeiros.
- **Harness de políticas**: compara RastroMED, baseline MED 1.0, heurísticas de score e saldo e um
  oráculo com rótulos (mesmo orçamento de NIs/top-k), pela CLI `harness`, pela API e pela página
  `/harness/` (React + Astryx). Veja [docs/HARNESS.md](docs/HARNESS.md).
- **Testes**: 122 testes `unittest`, executados em sandbox `bwrap` sem rede e com raiz somente
  leitura.

## Como rodar

```sh
python3.13 -m rastromed serve                       # UI + API em http://127.0.0.1:8767
python3.13 -m rastromed analyze --template mixed --seed 7
python3.13 -m rastromed analyze --template fanout --seed 11 --json
python3.13 -m rastromed report --run 1 --format md
python3.13 -m rastromed harness run                  # http://127.0.0.1:8767/harness/ na UI
python3.13 -m rastromed harness run --policies rastromed,first_receiver,risk_only,greedy,oracle_topk
```

```sh
sh tools/check.sh tools/sandbox_probe.py
sh tools/check.sh -m unittest discover -s tests -t .
sh tools/check.sh benchmark.py --output - > evaluation/results.json
```

## Resultados reais (16 casos sintéticos)

| Estratégia | Recuperação média | Precisão | Recall | NIs médias | Runtime médio |
| --- | ---: | ---: | ---: | ---: | ---: |
| `rastromed` | 61,37% | 1,0000 | 0,7067 | 9,06 | 2,13 ms |
| `med1_baseline` (só 1º recebedor) | 9,65% | 1,0000 | 0,1075 | 1,00 | 0,05 ms |
| `oracle_topk` (guloso, rótulos reais) | 61,79% | 1,0000 | 0,7120 | 9,06 | 0,41 ms |

Números detalhados, método e ressalvas em [evaluation/README.md](evaluation/README.md).

## Harness de políticas (bench-v1, 16 casos sintéticos)

| Política | Tipo | Recuperação média | Pooled | Precisão | Recall | NIs médias |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| `rastromed` | política | 61,37% | 56,07% | 1,0000 | 0,7067 | 9,06 |
| `risk_only` | heurística | 60,14% | 54,10% | 1,0000 | 0,7517 | 9,94 |
| `greedy` | heurística | 52,14% | 42,48% | 0,9911 | 0,7267 | 11,00 |
| `first_receiver` | baseline | 9,65% | 10,31% | 1,0000 | 0,1075 | 1,00 |
| `oracle_topk` | oráculo (não implantável) | 61,79% | 56,31% | 1,0000 | 0,7120 | 9,06 |

A NI raiz é sempre emitida e `max_transactions` limita NIs **adicionais** para todas as políticas.
O oráculo vê os rótulos, mas joga com o mesmo orçamento e as mesmas regras de devolução: é uma
referência, **não um teto estrito** (fica abaixo do RastroMED em `pulverization`). Guarde qualquer
holdout fora do repositório (`--cases /caminho/holdout.json --suite meu-holdout`). Definições, API
`POST /api/harness/run`, UI em `/harness/`, determinismo e limites em
[docs/HARNESS.md](docs/HARNESS.md).

## Limites

- Não é um sistema antifraude real: não acessa Pix, DICT, Banco Central ou PSPs, não usa dados reais
  e não implementa regulação, janelas reais de 72h/7 dias nem a API de marcação do DICT.
- Tudo é sintético: scores e limiares foram calibrados para este gerador; precisão saturada em 1,0
  e paridade com o oráculo são propriedades do mundo sintético, não evidência de acurácia real.
- MED 2.0 simplificado: uma transação raiz, cada conta expandida uma vez, sem ciclos, saldo em
  retrato único, atribuição gulosa, apenas o fluxo automatizado.
- O aceite das NIs é simulado (0,9/0,05), não é um modelo calibrado.
- Servidor local single-user, single-thread, somente loopback; não deve ser exposto.
- Deliberadamente fora do escopo: integrações reais, autenticação/multiusuário, Docker, modelos
  treináveis e qualquer fluxo de aprovação humana. O núcleo Python não tem dependências; a página
  opcional `/harness/` usa assets pré-construídos (React 19 + Astryx, fontes e CSS locais em
  `harness-dist/`) e só precisa de Node para ser reconstruída.

## Licença

MIT — veja [LICENSE](LICENSE).

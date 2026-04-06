# Otimização de rotas

**Em uma frase:** este projeto ajuda a decidir **em que ordem visitar vários endereços** para percorrer **menos caminho** no total — o mesmo tipo de pergunta que entregas, visitas técnicas ou equipes de campo enfrentam no dia a dia.

---

## Exemplo visual

Na região oeste do Rio de Janeiro, quatro paradas ligadas em ciclo. Os números **1 → 2 → 3 → 4** são a **sequência sugerida** depois da otimização (arquivo `rota.html` gerado pelo script). A linha azul liga as visitas nessa ordem e fecha o percurso.

![Mapa com rota otimizada e paradas numeradas](docs/mapa_rota_exemplo.png)

---

## Formato da planilha `data/locais_estruturado.csv`

O modo **estruturado** usa uma linha por parada. Colunas usuais (o programa aceita nomes em maiúsculas ou minúsculas):

| Coluna | Uso |
|--------|-----|
| `ordem` | Opcional — ordem no cadastro (só referência). |
| `codigo` | Opcional — identificador curto (ex.: P01). |
| `nome` | Opcional — nome amigável no mapa e nos relatórios. |
| `logradouro` | **Obrigatório** neste modo (junto com cidade e UF). |
| `numero` | Opcional. |
| `bairro` | Opcional. |
| `cidade` | **Obrigatório** no modo estruturado. |
| `uf` | **Obrigatório** no modo estruturado. |
| `cep` | Opcional. |
| `pais` | Opcional (padrão: Brasil, se ausente). |

**Alternativa:** em vez de logradouro/cidade/UF, pode usar só a coluna **`endereco`** com o texto completo em cada linha.

### Modelo de entrada (antes de exportar a rota)

```csv
ordem,codigo,nome,logradouro,numero,bairro,cidade,uf,cep
1,P01,Base Campo Grande,Júlio Diniz,,Campo Grande,Rio de Janeiro,RJ,
2,P02,Unidade Santa Cruz,R. Aporuna,111,Santa Cruz,Rio de Janeiro,RJ,
3,P03,Cliente Inhoaíba,R. Arapaçu,,Inhoaíba,Rio de Janeiro,RJ,
4,P04,Depósito Cosmos,Estr. do Encanamento,861,Cosmos,Rio de Janeiro,RJ,23068-225
```

### Exemplo de saída (após `--export` no mesmo arquivo)

Surge a coluna **`sequencia_rota`**: 1, 2, 3… na **ordem otimizada** de visita (alinhada aos números do mapa).

| sequencia_rota | ordem | codigo | nome | logradouro | numero | bairro | cidade | uf | cep |
|:---:|:---:|:---:|---|---|:---:|---|---|---|---|
| 1 | 1 | P01 | Base Campo Grande | Júlio Diniz | | Campo Grande | Rio de Janeiro | RJ | |
| 2 | 4 | P04 | Depósito Cosmos | Estr. do Encanamento | 861 | Cosmos | Rio de Janeiro | RJ | 23068-225 |
| 3 | 2 | P02 | Unidade Santa Cruz | R. Aporuna | 111 | Santa Cruz | Rio de Janeiro | RJ | |
| 4 | 3 | P03 | Cliente Inhoaíba | R. Arapaçu | | Inhoaíba | Rio de Janeiro | RJ | |

*(Valores reais dependem da geocodificação e da solução atual do otimizador.)*

---

## Por que isso importa?

Imagine que você tem várias paradas na cidade. Existem muitas ordens possíveis de visita. Algumas rotas “parecem” boas, mas somam mais quilômetros do que o necessário. Aqui o computador **propõe uma ordem** com base em regras e dados — e ainda **mostra o resultado em um mapa**, quando você quiser.

---

## O que tem neste repositório

| Parte | O que faz (em linguagem simples) |
|--------|-----------------------------------|
| **Vizinho mais próximo** | Uma estratégia rápida: “sempre ir ao ponto mais perto que ainda falta”. Fácil de entender, boa para aprender o problema. |
| **Google OR-Tools** | Uma ferramenta usada em contextos de logística e planejamento. Busca uma rota melhor quando a situação fica mais séria. |
| **Comparação** | Roda os dois jeitos nos mesmos pontos para você ver como uma solução simples e uma mais refinada podem diferir. |
| **Endereços reais** | Lê uma planilha (CSV ou Excel), converte endereços em coordenadas e monta a rota no mundo real. |
| **Mapa (HTML)** | Gera um arquivo que você abre no navegador e vê a rota desenhada no mapa. |
| **Exportação** | CSV, Excel (.xlsx) ou página HTML com tabela formatada e distância estimada do ciclo. |

---

## Tecnologias utilizadas

Python, com bibliotecas para **cálculo**, **gráficos**, **otimização** (OR-Tools), **leitura de planilhas** e **mapas interativos**. Nada de interface web complexa: o foco é clareza do fluxo e resultado visível.

---

## Como rodar no seu computador

1. **Instale o Python** (3.10 ou superior recomendado).
2. **Baixe o projeto** e abra a pasta no terminal.
3. **Instale as dependências:**

   ```bash
   pip install -r requirements.txt
   ```

4. **Experimente os exemplos:**

   ```bash
   python nearest_neighbor.py
   python ortools_tsp.py
   python compare_algorithms.py
   ```

5. **Rota a partir de planilha** (precisa de internet para buscar as coordenadas):

   ```bash
   python csv_to_route.py data/locais_estruturado.csv --map rota.html
   python csv_to_route.py data/enderecos_exemplo.csv --map rota.html
   ```

   Depois abra o `rota.html` no navegador.

6. **Gravar resultado com sequência otimizada** (coluna `sequencia_rota` e linhas reordenadas):

   ```bash
   python csv_to_route.py data/locais_estruturado.csv --export data/locais_estruturado.csv --map rota.html
   ```

   Outros formatos apresentáveis:

   ```bash
   python csv_to_route.py data/locais_estruturado.csv --export data/rota.xlsx --export data/rota.html --map rota.html
   ```

   - **`.csv`** — UTF-8 com BOM; `sequencia_rota` à esquerda.  
   - **`.xlsx`** — Excel com título, distância estimada do ciclo (km), cabeçalho destacado e linhas zebradas.  
   - **`.html`** — relatório com tabela estilizada (útil para enviar ou imprimir/PDF pelo navegador).

   O parâmetro `--export-ordenado arquivo.csv` equivale a `--export arquivo.csv`.

7. **Entrada em Excel** (use o caminho real do seu arquivo):

   ```bash
   python csv_to_route.py caminho/para/sua_planilha.xlsx --sheet NomeDaAba --map rota.html
   ```

**Dica:** no CSV, textos com vírgulas devem ir **entre aspas**. O terminal precisa estar na pasta do projeto (ou use caminhos absolutos) para `data/...` ser encontrado.

---

## Observação honesta sobre endereços

A busca de coordenadas usa dados abertos (OpenStreetMap). Endereços muito específicos ou incomuns às vezes **não são encontrados** — nesse caso o script avisa e segue com os demais. Em projetos profissionais costuma-se combinar várias fontes ou APIs comerciais; aqui o objetivo é **aprender o fluxo completo** sem depender de serviços pagos.

---

## Quem pode se interessar

- Quem quer mostrar **raciocínio lógico** e **automação** em um problema concreto.  
- Quem estuda **dados**, **Python** ou **operações** (logística, campo, planejamento).  
- Recrutadores que buscam alguém que **explica o problema**, **implementa** e **entrega um resultado que dá para ver** (gráfico ou mapa).

---

## Repositório

Código e histórico de versões: [github.com/vitor-codes/otimiza-o-de-rotas](https://github.com/vitor-codes/otimiza-o-de-rotas)

---

*Projeto pensado para portfólio e estudo — do problema à visualização.*

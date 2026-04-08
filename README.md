# Otimização de rotas

**Em uma frase:** este projeto ajuda a decidir **em que ordem visitar vários endereços** para percorrer **menos caminho** no total — o mesmo tipo de pergunta que entregas, visitas técnicas ou equipes de campo enfrentam no dia a dia.

---

## Arquitetura do pipeline

O fluxo de dados é pensado como **cadeia explícita**: dados abertos de mapa → motor de rotas **no seu computador** → otimizador.

```mermaid
flowchart LR
  subgraph osm [OpenStreetMap]
    N[Nominatim / tiles no mapa]
  end
  subgraph local [Sua máquina]
    OSRM[OSRM em Docker :5000]
    ORT[Google OR-Tools TSP e VRP]
  end
  CSV[Planilha] --> N
  N -->|lat, lon| OSRM
  OSRM -->|matriz e geometria por rua| ORT
  ORT --> HTML[rota.html e exportações]
  N -.-> HTML
```

1. **OpenStreetMap** — geocodificação (Nominatim) e atribuição de mapa no HTML.  
2. **OSRM local** — `docker compose up` expõe a API em `http://127.0.0.1:5000` (padrão do script). Os grafos vêm de um extract OSM (`.osm.pbf` → `.osrm`).  
3. **OR-Tools** — recebe a matriz de distâncias (metros) e resolve TSP (`--vehicles 1`) ou VRP/CVRP (`--vehicles` ≥ 2, `demanda` opcional).

**Sem Docker:** use `--routing-mode straight` (só Haversine) ou `--routing-provider cloud` (serviços públicos instáveis, só para teste).

---

## Exemplo visual

Saída típica do `rota.html` após `python csv_to_route.py data/enderecos_exemplo.csv --map rota.html` com **OSRM local** (grafo Rio de Janeiro) e **OR-Tools** no TSP.

Na **zona oeste** (bairro **Cosmos**, vias como *Avenida Cesário de Melo* e *Avenida Dom João VI*), quatro paradas aparecem como marcadores azuis **1 → 2 → 3 → 4** — a **ordem otimizada** de visita. A polilinha azul segue **as ruas** (não é linha reta entre pontos): matriz e geometria vêm do OSM processado pelo OSRM; a sequência é decidida pelo otimizador sobre a matriz de distâncias.

![Rota otimizada por ruas — Cosmos e adjacências, Rio de Janeiro (OSRM + OR-Tools)](docs/mapa_rota_exemplo.png)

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
| `demanda` | Opcional — inteiro por parada (**CVRP**). O depósito (primeira linha) deve ter demanda **0**. Se a soma das demandas for **> 0**, use `--vehicle-capacity`. |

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
| **VRP / CVRP** | Vários veículos (`--vehicles`), saindo do **depósito na linha 1** (índice 0). Capacidade opcional com coluna **`demanda`** e `--vehicle-capacity`. Ver `ortools_vrp.py`. |
| **OSRM (Docker)** | `docker-compose.yml` + pasta `osrm-data/` — API de rotas em `http://127.0.0.1:5000` alinhada ao OpenStreetMap. |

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

5. **OSRM no Docker (recomendado para rota por ruas)**  
   - Coloque o extract **`.pbf`** na raiz do projeto ou em `osrm-data/` (ex.: `rio-de-janeiro.pbf`).  
   - Com **Docker Desktop a correr**, gere o grafo (extract → partition → customize) com o script:

   ```powershell
   .\build-osrm.ps1
   ```

   (Em Linux/macOS: `bash scripts/build-osrm.sh`.) O `docker-compose.yml` usa por defeito `rio-de-janeiro.osrm` gerado a partir de `rio-de-janeiro.pbf`; para outro ficheiro: `.\build-osrm.ps1 -PbfFile "estado.osm.pbf"` e ajuste o `command` no compose.  
   - Suba a API:

   ```bash
   docker compose up -d
   ```

   Confirme `http://127.0.0.1:5000`. O `csv_to_route.py` usa essa URL por defeito.

6. **Rota a partir de planilha** (internet para geocodificar; OSRM local para distâncias em modo `real`):

   ```bash
   python csv_to_route.py data/locais_estruturado.csv --map rota.html
   python csv_to_route.py data/enderecos_exemplo.csv --map rota.html
   ```

   Depois abra o `rota.html` no navegador.

7. **Gravar resultado com sequência otimizada** (coluna `sequencia_rota` e linhas reordenadas):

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

8. **Entrada em Excel** (use o caminho real do seu arquivo):

   ```bash
   python csv_to_route.py caminho/para/sua_planilha.xlsx --sheet NomeDaAba --map rota.html
   ```

9. **VRP — vários veículos** (Vehicle Routing Problem): o depósito é sempre a **primeira linha** da planilha (índice 0). Cada veículo faz um percurso que começa e termina no depósito.

   ```bash
   python csv_to_route.py data/locais_estruturado.csv --vehicles 2 --map rota.html
   ```

   - Com **`--vehicles 1`** (padrão) o comportamento é **TSP** (um único circuito).  
   - Com **`--vehicles 2`** ou mais, o OR-Tools resolve **VRP** (divide clientes entre veículos minimizando a soma das distâncias na matriz).  
   - No mapa, cada veículo tem **cor de linha** diferente; a exportação ganha colunas **`veiculo`** e **`sequencia_no_veiculo`**.  
   - **CVRP** (com capacidade): inclua a coluna **`demanda`** (0 no depósito) e passe **`--vehicle-capacity N`** (mesma capacidade para todos os veículos). A soma das demandas não pode exceder `N × número de veículos`.

   Exemplo só do solver (matriz fictícia):

   ```bash
   python ortools_vrp.py
   ```

**Dica:** no CSV, textos com vírgulas devem ir **entre aspas**. O terminal precisa estar na pasta do projeto (ou use caminhos absolutos) para `data/...` ser encontrado.

---

## Observação honesta sobre endereços

A busca de coordenadas usa dados abertos (OpenStreetMap). Endereços muito específicos ou incomuns às vezes **não são encontrados** — nesse caso o script avisa e segue com os demais. Em projetos profissionais costuma-se combinar várias fontes ou APIs comerciais; aqui o objetivo é **aprender o fluxo completo** sem depender de serviços pagos.

---


# Recetor OFDM IEEE 802.11a — GNU Radio

Projeto desenvolvido no âmbito da unidade curricular de **Comunicações Digitais (CDIG)**, do Mestrado em Engenharia Eletrotécnica e de Computadores da Faculdade de Engenharia da Universidade do Porto (FEUP).

O objetivo do projeto é estudar, implementar em GNU Radio, avaliar e melhorar uma cadeia de receção OFDM IEEE 802.11a, recorrendo a sinais sintéticos, gravações de sinais reais e ao dispositivo SDR ADALM-PLUTO.

O trabalho tem como base a implementação de código aberto [gr-ieee802-11](https://github.com/bastibl/gr-ieee802-11), de Bastian Bloessl e colaboradores, e o módulo [gr-foo](https://github.com/bastibl/gr-foo). Os algoritmos de base de sincronização, equalização e descodificação pertencem à implementação de referência; as contribuições do projeto consistem na construção e análise progressiva da cadeia de receção, no desenvolvimento de ferramentas próprias de monitorização e avaliação e na introdução e validação experimental de melhorias.

## Arquitetura do recetor

```mermaid
flowchart TD
    A["Amostras I/Q — ficheiro ou ADALM-PLUTO"] --> B["Filtro passa-baixo (versão final)"]
    B --> C["Autocorrelação e Sync Short"]
    C --> D["Sync Long e remoção do prefixo cíclico"]
    D --> E["FFT de 64 pontos"]
    E --> F["Frame Equalizer e descodificação SIGNAL"]
    F --> G["Decode MAC: DATA e validação FCS"]
    G --> H["Tramas MAC / PCAP"]
    H --> I["Receiver Monitor"]
    H --> J["Wireshark"]
```

A cadeia utiliza uma frequência de amostragem de 20 MS/s, uma FFT de 64 pontos e 52 subportadoras ativas (48 de dados e 4 pilotos).

## Desenvolvimento do projeto

### Estudo e validação da cadeia de receção

| Semana | Trabalho realizado |
| --- | --- |
| 1 | Autocorrelação do preâmbulo curto e análise da janela de observação. |
| 2 | Deteção de tramas com Sync Short, limiar de deteção e proteção numérica. |
| 3 | Sync Long, sincronização temporal e correção do desvio de frequência (CFO). |
| 4 | Alinhamento dos símbolos OFDM, remoção do prefixo cíclico e FFT. |
| 5 | Análise da correção de fase através das subportadoras piloto. |
| 6 | Estimação e equalização do canal, multipercurso e descodificação do campo SIGNAL. |
| 7 | Descodificação do campo DATA, deinterleaving, descrambling e validação do CRC. |
| 8 | Estudo da descodificação Viterbi, receção com ADALM-PLUTO e integração com Wireshark. |

### Melhorias e contribuições próprias

| Fase | Contribuição |
| --- | --- |
| 1 | Desenvolvimento do **SDR Wi-Fi Receiver Monitor**, com controlo da receção e análise de capturas. |
| 2 | Automatização da comparação dos equalizadores LS, LMS, COMB e STA. |
| 3 | Proteção numérica do denominador da autocorrelação normalizada. |
| 4 | Benchmark automático da Packet Error Rate (PER) em função do SNR e do multipercurso; avaliação do limiar de deteção. |
| 5 | Avaliação de técnicas de pré-processamento e integração de um filtro FIR passa-baixo no recetor offline e no recetor Pluto. |

## SDR Wi-Fi Receiver Monitor

A aplicação gráfica, desenvolvida em Python com PyQt5 e PyQtGraph, permite:

- Selecionar a banda, o canal, o ganho de receção e o equalizador.
- Iniciar e parar a aquisição com o ADALM-PLUTO.
- Acompanhar a contagem e os tipos de tramas, modulações, taxas físicas e estimativas de SNR.
- Identificar pontos de acesso através de tramas Beacon e Probe Response.
- Monitorizar avisos de overflow, consultar sessões anteriores e analisar ficheiros PCAP offline.
- Exportar estatísticas em CSV, produzir uma cópia PCAP com cabeçalho Radiotap corrigido e abrir capturas no Wireshark.

O monitor recebe um canal de cada vez. O SNR apresentado é uma estimativa do recetor, não uma medida calibrada de RSSI. As contagens de overflow não correspondem diretamente a um número de amostras perdidas. A estimativa de SNR do COMB não é utilizada nas estatísticas quando esse equalizador é identificado.

## Configuração final

| Parâmetro | Valor |
| --- | --- |
| Frequência de amostragem | 20 MS/s |
| FFT | 64 pontos |
| Atraso da autocorrelação | 16 amostras |
| Janela do numerador | 48 amostras |
| Janela do denominador | 64 amostras |
| Limite inferior do denominador | 10⁻⁴ |
| Threshold de deteção | 0,50 |
| Minimum Plateau | 32 |
| Equalizador por defeito | STA |
| Filtro passa-baixo | FIR, janela de Hamming |
| Frequência de corte | 8,5 MHz |
| Largura de transição | 1 MHz |
| Decimação | 1 |

## Principais resultados experimentais

A avaliação quantitativa utiliza uma gravação sintética de referência com 98 tramas completas nas primeiras 198 500 amostras, ruído branco gaussiano complexo (AWGN), modelos de canal plano e com multipercurso e sementes de ruído reproduzíveis. A PER é calculada a partir das tramas transmitidas e das tramas de referência recuperadas, excluindo duplicados e tramas desconhecidas.

- A comparação dos equalizadores permitiu selecionar o STA para as experiências seguintes, devido ao seu desempenho nas condições de multipercurso forte estudadas.
- A avaliação do threshold mostrou que aumentar o limiar de 0,50 para 0,55 podia prejudicar a deteção em condições de baixo SNR.
- A proteção numérica da autocorrelação evita divisões por denominadores demasiado pequenos.
- A filtragem passa-baixo melhorou a PER nos ensaios sintéticos de baixo SNR indicados abaixo.

Resultados locais para o STA, canal plano, threshold de 0,50 e três sementes de ruído:

| SNR | PER sem filtro | PER com filtro |
| --- | ---: | ---: |
| 2 dB | 88,10% | 62,93% |
| 4 dB | 7,14% | 1,02% |
| 6 dB | 0% | 0% |

Em testes adicionais, a contagem de tramas com CRC válido manteve-se em 482 numa gravação real do Pluto e em 304 numa gravação sintética 16-QAM. Estes resultados referem-se aos conjuntos de dados e condições testados, não a uma garantia de melhoria em todos os canais ou níveis de sinal.

Foram também avaliadas configurações com DC Blocker e AGC2. Não foram integradas na versão final, uma vez que não apresentaram vantagens suficientes nos ensaios realizados.

## Ambiente de desenvolvimento

- Windows 11 e Radioconda
- GNU Radio 3.10 e GNU Radio Companion (GRC)
- Módulos `gr-ieee802-11`, `gr-foo` e `gr-iio`
- Python, NumPy, SciPy, PyQt5 e PyQtGraph
- ADALM-PLUTO, para receção RF
- Wireshark, para análise de tramas
- Git e GitHub

## Estrutura do repositório

```text
trabalho/
├── grc/          # Flowgraphs das oito semanas e das melhorias
├── scripts/      # Monitor, leitura PCAP, estatísticas e benchmarks
├── resultados/   # Gráficos e capturas experimentais
├── .gitignore
└── README.md
```

| Ficheiro | Função |
| --- | --- |
| `grc/melhorias_wifi_gerador.grc` | Geração de sinais Wi-Fi sintéticos. |
| `grc/melhorias_equalizadores_offline.grc` | Recetor offline de referência para os equalizadores. |
| `grc/melhorias_deteccao_offline.grc` | Recetor offline com proteção numérica. |
| `grc/melhorias_preprocessamento_offline.grc` | Recetor offline com proteção numérica e filtro passa-baixo. |
| `grc/melhorias_pluto_monitor.grc` | Recetor Pluto utilizado pelo monitor. |
| `scripts/receiver_monitor.py` | Interface gráfica. |
| `scripts/receiver_worker.py` | Execução e controlo do flowgraph. |
| `scripts/pcap_reader.py` | Leitura incremental e interpretação de ficheiros PCAP. |
| `scripts/receiver_stats.py` | Estatísticas de receção. |
| `scripts/receiver_tools.py` | Gestão de sessões e exportação de resultados. |
| `scripts/benchmark_equalizers.py` | Comparação experimental dos equalizadores. |
| `scripts/benchmark_channel.py` | Avaliação do desempenho em diferentes condições de canal. |
| `scripts/benchmark_per.py` | Avaliação automatizada da PER. |
| `scripts/wireshark_live.py` | Encaminhamento de capturas para o Wireshark via TCP local. |

## Execução

### Preparação

1. Instalar o Radioconda e confirmar a disponibilidade dos módulos GNU Radio utilizados.
2. Abrir os flowgraphs necessários no GNU Radio Companion e gerar os ficheiros Python com **F5**. Os ficheiros `.py` gerados em `grc/` estão excluídos do controlo de versões pelo `.gitignore`.
3. Para os ensaios offline, disponibilizar as gravações I/Q localmente. Os caminhos predefinidos dos scripts assumem uma pasta `dados/` ao lado de `trabalho/`. A gravação de referência do benchmark PER (`semana2_wifi_gerado.bin`) não está incluída no repositório; é necessária para reproduzir exatamente os resultados apresentados. Os flowgraphs históricos podem necessitar da atualização dos caminhos locais dos ficheiros.

Os comandos seguintes devem ser executados no Radioconda Prompt, a partir da pasta `scripts/`.

### Monitorização com o ADALM-PLUTO

Gerar primeiro `melhorias_pluto_monitor.py` a partir do respetivo `.grc`, ligar o Pluto e executar:

```cmd
python receiver_monitor.py
```

Na interface, selecionar a banda, o canal e o ganho de receção, mantendo o STA ou escolhendo outro equalizador. Iniciar a receção. Utilizar redes próprias ou autorizadas na demonstração.

### Comparação dos equalizadores

Gerar `melhorias_equalizadores_offline.py` e disponibilizar a gravação de entrada. Por exemplo:

```cmd
python benchmark_equalizers.py --iq-path "..\..\dados\semana8_pluto_canal100.bin" --equalizers LS LMS COMB STA
```

### Comparação da PER com e sem filtro

Gerar ambos os flowgraphs offline (`melhorias_deteccao_offline.grc` e `melhorias_preprocessamento_offline.grc`) e disponibilizar a gravação sintética de referência.

Sem filtro:

```cmd
python benchmark_per.py --flowgraph "..\grc\melhorias_deteccao_offline.py" --equalizers STA --channels plano --snr 2 4 6
```

Com filtro:

```cmd
python benchmark_per.py --flowgraph "..\grc\melhorias_preprocessamento_offline.py" --equalizers STA --channels plano --snr 2 4 6
```

Os dois comandos mantêm a mesma referência e as mesmas sementes de ruído. Os resultados são guardados em ficheiros de análise na pasta de dados. Para consultar as opções disponíveis, executar o script com `--help`.

## Documentação e resultados

A documentação detalhada do desenvolvimento, fundamentação teórica, experiências e conclusões encontra-se na [Wiki do projeto](https://github.com/Ze0nBD/Comunicacoes-Digitais-CDIG/wiki).

Os gráficos e capturas publicados estão disponíveis na pasta [resultados/](resultados/).

## Limitações e trabalho futuro

- Não é possível calcular diretamente a PER de uma rede observada passivamente sem conhecer o número de tramas efetivamente transmitidas.
- A aquisição com o Pluto pode apresentar overflows devido às limitações da transferência e do processamento de amostras.
- Foi explorada a transmissão e receção de mensagens por RF com um único Pluto em full-duplex. A geração das tramas MAC foi confirmada, mas a recuperação da mensagem através do canal RF não foi validada. A experiência apresentou underflows e overflows, sendo a capacidade de transferência USB uma possível limitação, não uma causa definitivamente isolada.
- A comunicação RF bidirecional, a transferência de ficheiros e a avaliação com condições de canal adicionais ficam como propostas de trabalho futuro.

## Referências

1. Bloessl, B., Segata, M., Sommer, C., & Dressler, F. (2013). *An IEEE 802.11a/g/p OFDM Receiver for GNU Radio*. Proceedings of the Second Workshop on Software Radio Implementation Forum (SRIF '13).
2. [gr-ieee802-11 — Implementação de referência](https://github.com/bastibl/gr-ieee802-11).
3. [gr-foo — Blocos auxiliares GNU Radio](https://github.com/bastibl/gr-foo).
4. [GNU Radio](https://www.gnuradio.org/).
5. [Analog Devices — ADALM-PLUTO](https://www.analog.com/en/resources/evaluation-hardware-and-software/evaluation-boards-kits/adalm-pluto.html).

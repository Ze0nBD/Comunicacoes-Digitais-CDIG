"""Qt monitor for classic PCAP files produced by the SDR Wi-Fi receiver."""
import argparse
import codecs
import os
import shutil
import subprocess
from pathlib import Path
import sys
import time
from datetime import datetime
from uuid import uuid4

from PyQt5 import QtCore, QtGui, QtWidgets
import pyqtgraph as pg

from pcap_reader import PcapReader, PHY
from receiver_stats import ReceiverStats
from receiver_tools import (EQUALIZERS, OverflowCounter, save_session, load_session,
                            sessions, export_csv, corrected_pcap)

PROJECT = Path(__file__).resolve().parent.parent
GRAPH = PROJECT / 'grc' / 'melhorias_pluto_monitor.py'
WORKER = Path(__file__).resolve().with_name('receiver_worker.py')
DEFAULT_DIR = PROJECT.parent / 'dados'
CHANNELS = {'2,4 GHz': list(range(1, 14)),
            '5 GHz': [36, 40, 44, 48, 52, 56, 60, 64, 100, 104, 108, 112,
                      116, 120, 124, 128, 132, 136, 140, 144, 149, 153, 157, 161, 165]}


def frequency_mhz(channel):
    return 2484 if channel == 14 else 2407 + 5*channel if channel <= 13 else 5000 + 5*channel


class ReceiverMonitor(QtWidgets.QMainWindow):
    def __init__(self, path=None, live=False, channel=None):
        super().__init__()
        self.live = live
        self.channel = channel
        self.window_seconds = 60
        self.reader = None
        self.path = None
        self.managed = False
        self.stopping = False
        self.closing = False
        self.process = None
        self.capture_dir = DEFAULT_DIR
        self.started_at = None
        self.log_text = ''
        self.overflow = OverflowCounter()
        self.session = {}
        self.session_pending = False
        self.session_rows = []
        self.stats = ReceiverStats(history_seconds=60)
        self.last_arrival = None
        self.finished = True
        self.setWindowTitle('SDR Wi-Fi Receiver Monitor — v4.1')
        self.resize(1280, 850)
        self.setMinimumSize(980, 660)
        pg.setConfigOptions(antialias=True, background='#172331', foreground='#c7d4e4')
        root = QtWidgets.QWidget()
        self.setCentralWidget(root)
        layout = QtWidgets.QVBoxLayout(root)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)
        title = QtWidgets.QLabel('SDR Wi-Fi Receiver Monitor')
        title.setObjectName('heading')
        layout.addWidget(title)
        self.source = QtWidgets.QLabel('Nenhuma captura aberta')
        self.source.setWordWrap(True)
        layout.addWidget(self.source)
        self.status = QtWidgets.QLabel('Recetor parado.')
        self.status.setObjectName('status')
        layout.addWidget(self.status)
        panel = QtWidgets.QGridLayout()
        self.band = QtWidgets.QComboBox()
        self.band.addItems(list(CHANNELS))
        self.band.setCurrentText('5 GHz')
        self.channel_choice = QtWidgets.QComboBox()
        self.gain = QtWidgets.QSpinBox()
        self.gain.setRange(0, 60)
        self.gain.setValue(40)
        self.gain.setSuffix(' dB')
        self.band.currentIndexChanged.connect(self.update_channels)
        self.update_channels()
        self.channel_choice.setCurrentIndex(self.channel_choice.findData(100))
        panel.addWidget(QtWidgets.QLabel('Banda'), 0, 0)
        panel.addWidget(self.band, 0, 1)
        panel.addWidget(QtWidgets.QLabel('Canal'), 0, 2)
        panel.addWidget(self.channel_choice, 0, 3)
        panel.addWidget(QtWidgets.QLabel('Ganho RX'), 0, 4)
        panel.addWidget(self.gain, 0, 5)
        self.equalizer = QtWidgets.QComboBox()
        self.equalizer.addItems(EQUALIZERS)
        self.equalizer.setCurrentText('STA')
        panel.addWidget(QtWidgets.QLabel('Equalizador'), 0, 6)
        panel.addWidget(self.equalizer, 0, 7)
        panel.addWidget(QtWidgets.QLabel('20 MS/s (fixo)'), 0, 8)
        self.start_button = QtWidgets.QPushButton('Iniciar recetor')
        self.stop_button = QtWidgets.QPushButton('Parar')
        self.open_button = QtWidgets.QPushButton('Abrir PCAP offline')
        self.follow_button = QtWidgets.QPushButton('Acompanhar PCAP externo')
        self.dir_button = QtWidgets.QPushButton('Pasta das capturas…')
        self.start_button.clicked.connect(self.start_receiver)
        self.stop_button.clicked.connect(self.stop_receiver)
        self.open_button.clicked.connect(lambda: self.choose_pcap(False))
        self.follow_button.clicked.connect(lambda: self.choose_pcap(True))
        self.dir_button.clicked.connect(self.choose_directory)
        for i, button in enumerate((self.start_button, self.stop_button, self.open_button,
                                    self.follow_button, self.dir_button)):
            panel.addWidget(button, 1, i, 1, 2 if i == 4 else 1)
        self.dir_label = QtWidgets.QLabel(str(self.capture_dir))
        self.dir_label.setWordWrap(True)
        self.csv_button = QtWidgets.QPushButton('Exportar CSV')
        self.wireshark_button = QtWidgets.QPushButton('Abrir no Wireshark')
        self.correct_button = QtWidgets.QPushButton('Exportar PCAP corrigido')
        self.csv_button.clicked.connect(self.save_csv)
        self.wireshark_button.clicked.connect(self.open_wireshark)
        self.correct_button.clicked.connect(self.save_corrected)
        panel.addWidget(self.csv_button, 1, 6)
        panel.addWidget(self.wireshark_button, 1, 7)
        panel.addWidget(self.correct_button, 1, 8)
        panel.addWidget(self.dir_label, 2, 0, 1, 9)
        layout.addLayout(panel)
        self.tabs = QtWidgets.QTabWidget()
        layout.addWidget(self.tabs, 1)
        overview = QtWidgets.QWidget()
        overview_layout = QtWidgets.QVBoxLayout(overview)
        self.tabs.addTab(overview, 'Monitor')
        cards = QtWidgets.QGridLayout()
        self.values = {}
        for i, (key, label) in enumerate([
            ('count', 'Tramas'), ('duration', 'Duração PCAP'), ('rate', 'Média global de tramas/s'),
            ('snr', 'SNR médio'), ('min', 'SNR mínimo'), ('max', 'SNR máximo'),
            ('recent', 'Tramas/s — até 5 s'), ('aps', 'Pontos de acesso')]):
            box = QtWidgets.QFrame()
            box.setObjectName('metric')
            v = QtWidgets.QVBoxLayout(box)
            caption = QtWidgets.QLabel(label)
            caption.setWordWrap(True)
            v.addWidget(caption)
            value = QtWidgets.QLabel('—')
            value.setObjectName('value')
            v.addWidget(value)
            self.values[key] = value
            cards.addWidget(box, i // 4, i % 4)
        overview_layout.addLayout(cards)
        state_row = QtWidgets.QHBoxLayout()
        self.activity = QtWidgets.QLabel('Sem captura')
        self.overflow_label = QtWidgets.QLabel('Notificações de overflow: —')
        self.overflow_label.setToolTip('Indicações O recebidas do gr-iio; podem chegar em grupos e não representam o número de amostras perdidas.')
        state_row.addWidget(self.activity)
        state_row.addStretch()
        state_row.addWidget(self.overflow_label)
        overview_layout.addLayout(state_row)
        controls = QtWidgets.QHBoxLayout()
        controls.addWidget(QtWidgets.QLabel('Histórico dos gráficos:'))
        self.history = QtWidgets.QComboBox()
        for seconds in (10, 30, 60):
            self.history.addItem(f'{seconds} s', seconds)
        self.history.setCurrentIndex(2)
        self.history.currentIndexChanged.connect(self.change_history)
        controls.addWidget(self.history)
        controls.addStretch()
        overview_layout.addLayout(controls)
        charts = QtWidgets.QHBoxLayout()
        self.rate_plot = pg.PlotWidget(title='Tramas por segundo | últimos 60 s')
        self.snr_plot = pg.PlotWidget(title='SNR médio por segundo | últimos 60 s')
        for plot, unit in [(self.rate_plot, 'tramas/s'), (self.snr_plot, 'dB')]:
            plot.showGrid(x=True, y=True, alpha=0.25)
            plot.setLabel('bottom', 'Tempo desde a primeira trama', units='s')
            plot.setLabel('left', unit)
            charts.addWidget(plot, 1)
        self.rate_curve = self.rate_plot.plot(pen=pg.mkPen('#62b0ff', width=2), symbol='o', symbolSize=3)
        self.snr_curve = self.snr_plot.plot(pen=pg.mkPen('#62d8a9', width=2), symbol='o', symbolSize=3, connect='finite')
        overview_layout.addLayout(charts, 2)
        tables = QtWidgets.QHBoxLayout()
        self.category_table = self.make_table(['Categoria', 'Tramas', '%'])
        self.type_table = self.make_table(['Tipo de trama', 'Tramas', '%'])
        self.phy_table = self.make_table(['Mbit/s', 'Modulação / código', 'Tramas', '%'])
        for table in (self.category_table, self.type_table, self.phy_table):
            h = table.horizontalHeader()
            h.setSectionResizeMode(QtWidgets.QHeaderView.ResizeToContents)
            h.setSectionResizeMode(0 if table is not self.phy_table else 1, QtWidgets.QHeaderView.Stretch)
        for table in (self.category_table, self.type_table, self.phy_table):
            tables.addWidget(table, 1)
        overview_layout.addLayout(tables, 3)
        ap_page = QtWidgets.QWidget()
        ap_layout = QtWidgets.QVBoxLayout(ap_page)
        self.ap_summary = QtWidgets.QLabel('0 pontos de acesso detetados')
        ap_layout.addWidget(self.ap_summary)
        self.ap_table = self.make_table(['SSID', 'BSSID', 'Canal anunciado', 'Beacons',
                                         'Probe Resp.', 'BI (TU)', 'SNR méd. (dB)', 'Última receção'])
        h = self.ap_table.horizontalHeader()
        h.setSectionResizeMode(QtWidgets.QHeaderView.ResizeToContents)
        h.setMinimumSectionSize(64)
        h.setStretchLastSection(False)
        for col, width in ((0, 245), (1, 180)):
            h.setSectionResizeMode(col, QtWidgets.QHeaderView.Interactive)
            h.resizeSection(col, width)
        h.setSectionResizeMode(7, QtWidgets.QHeaderView.Interactive)
        h.resizeSection(7, 150)
        ap_layout.addWidget(self.ap_table, 1)
        hint = QtWidgets.QLabel('Apenas Beacon e Probe Response descodificados. Canal anunciado obtido dos elementos DS/HT; — significa indisponível. SNR médio apenas destas tramas. BI = intervalo nominal entre Beacons. A última receção é relativa ao relógio da captura.')
        hint.setWordWrap(True)
        ap_layout.addWidget(hint)
        self.tabs.addTab(ap_page, 'Pontos de acesso')
        self.diagnostic = QtWidgets.QPlainTextEdit()
        self.diagnostic.setReadOnly(True)
        self.diagnostic.setPlaceholderText('Mensagens do processo GNU Radio aparecem aqui.')
        self.tabs.addTab(self.diagnostic, 'Diagnóstico')
        session_page = QtWidgets.QWidget()
        sl = QtWidgets.QVBoxLayout(session_page)
        self.session_table = self.make_table(['Início', 'Canal', 'Ganho (dB)', 'Equalizador', 'Tramas', 'Duração PCAP (s)', 'SNR (dB)', 'Overflows (O)', 'Estado', 'PCAP'])
        self.session_table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeToContents)
        self.session_table.horizontalHeader().setSectionResizeMode(9, QtWidgets.QHeaderView.Stretch)
        self.session_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.session_table.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        sl.addWidget(self.session_table)
        sr = QtWidgets.QHBoxLayout()
        reload_button = QtWidgets.QPushButton('Atualizar histórico')
        reload_button.clicked.connect(self.reload_sessions)
        self.session_open = QtWidgets.QPushButton('Abrir sessão selecionada')
        self.session_open.clicked.connect(self.open_session)
        sr.addWidget(reload_button); sr.addWidget(self.session_open); sr.addStretch()
        sl.addLayout(sr)
        sl.addWidget(QtWidgets.QLabel('Sessões geridas pela aplicação, guardadas localmente na pasta das capturas.'))
        self.tabs.addTab(session_page, 'Sessões')
        self.note = QtWidgets.QLabel('SNR estimado pelo recetor (não é RSSI calibrado). '
                                     'O PCAP original tem frequência Radiotap fixa; a cópia corrigida omite potência fictícia. '
                                     'COMB: SNR indisponível quando o equalizador é conhecido. Os timestamps são do computador, não da RF.')
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        self.setStyleSheet('''
            QMainWindow, QWidget { background: #101923; color: #dce6f2; font-size: 13px; }
            QLabel#heading { font-size: 24px; font-weight: bold; }
            QLabel#status { color: #75c4ff; }
            QFrame#metric { background: #1b2a39; border: 1px solid #304254; border-radius: 6px; }
            QFrame#metric QLabel { background: transparent; }
            QLabel#value { font-size: 24px; font-weight: bold; color: #a7d6ff; }
            QTableWidget { background: #172331; alternate-background-color: #1b2a39; gridline-color: #304254; }
            QTabWidget::pane { border: 1px solid #304254; }
            QTabBar::tab { background: #1b2a39; padding: 8px 18px; }
            QTabBar::tab:selected { background: #304254; color: #a7d6ff; }
            QComboBox, QSpinBox { background: #1b2a39; color: #dce6f2; border: 1px solid #40566c; border-radius: 4px; padding: 4px; }
            QSpinBox::up-button, QSpinBox::down-button { background: #304254; width: 18px; }
            QScrollBar:vertical { background: #172331; width: 12px; margin: 0; }
            QScrollBar:horizontal { background: #172331; height: 12px; margin: 0; }
            QScrollBar::handle { background: #526b83; border-radius: 4px; min-height: 22px; min-width: 22px; }
            QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
            QScrollBar::add-page, QScrollBar::sub-page { background: #172331; }
            QPushButton { background: #263648; border: 1px solid #40566c; border-radius: 4px; padding: 6px; }
            QPushButton:hover { background: #304c66; }
            QPushButton:disabled { color: #78889a; background: #172331; }
            QPlainTextEdit { background: #172331; }
            QHeaderView::section { background: #263648; color: #dce6f2; padding: 5px; border: none; }
        ''')
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.refresh(True)
        self.tabs.currentChanged.connect(lambda _: self.refresh(False))
        self.reload_sessions()
        self.update_controls()
        if path is not None:
            self.open_capture(path, live, channel)


    @staticmethod
    def make_table(headers):
        t = QtWidgets.QTableWidget(0, len(headers))
        t.setHorizontalHeaderLabels(headers)
        t.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        t.verticalHeader().hide()
        t.setAlternatingRowColors(True)
        t.setVerticalScrollMode(QtWidgets.QAbstractItemView.ScrollPerItem)
        t.setHorizontalScrollMode(QtWidgets.QAbstractItemView.ScrollPerPixel)
        t.verticalHeader().setDefaultSectionSize(26)
        t.setWordWrap(False)
        t.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        return t

    def fill_table(self, table, rows):
        table.setUpdatesEnabled(False)
        try:
            table.setRowCount(len(rows))
            for r, row in enumerate(rows):
                for c, value in enumerate(row):
                    value = str(value)
                    item = table.item(r, c)
                    if item is None:
                        table.setItem(r, c, QtWidgets.QTableWidgetItem(value))
                    elif item.text() != value:
                        item.setText(value)
        finally:
            table.setUpdatesEnabled(True)

    def change_history(self, _):
        self.window_seconds = self.history.currentData()
        self.rate_plot.setTitle(f'Tramas por segundo | últimos {self.window_seconds} s')
        self.snr_plot.setTitle(f'SNR médio por segundo | últimos {self.window_seconds} s')
        self.refresh(False)

    def refresh(self, changed):
        s = self.stats
        if self.live:
            idle = None if self.last_arrival is None else time.monotonic() - self.last_arrival
            label, color = ('À espera da primeira trama', '#e4b66a') if idle is None else ('Receção ativa', '#62d8a9') if idle < 3 else (f'Sem novas tramas há {idle:.0f} s', '#e4b66a')
        else:
            label, color = ('Captura terminada / offline' if self.path else 'Sem captura', '#a7b5c5')
        self.activity.setText(label)
        self.activity.setStyleSheet(f'color: {color}; font-weight: bold;')
        count = self.overflow.count if self.process is not None or self.session_pending else self.session.get('overflow_notifications')
        count_text = '—' if count is None else str(count)
        self.overflow_label.setText(f'Notificações de overflow: {count_text}')
        self.values['snr'].setToolTip('COMB: SNR indisponível (valor fixo no código original).' if s.equalizer == 'COMB' else 'Estimativa do recetor; não é RSSI calibrado.')
        def fmt(x, digits=1, suffix=''):
            return '—' if x is None else f'{x:.{digits}f}{suffix}'
        if changed:
            self.values['count'].setText(f'{s.count:,}'.replace(',', ' '))
            self.values['duration'].setText(fmt(s.duration if s.count else None, 2, ' s'))
            self.values['rate'].setText(fmt(s.average_rate, 2))
            self.values['snr'].setText(fmt(s.average_snr, 2, ' dB'))
            self.values['min'].setText(fmt(s.snr_min, 0, ' dB'))
            self.values['max'].setText(fmt(s.snr_max, 0, ' dB'))
            def percent(n):
                return f'{100*n/s.count:.1f}' if s.count else '0.0'
            self.fill_table(self.category_table, [(k, s.categories[k], percent(s.categories[k]))
                                                   for k in ('Management', 'Control', 'Data', 'Extension')])
            self.fill_table(self.type_table, [(k, n, percent(n)) for k, n in s.subtypes.most_common()])
            self.fill_table(self.phy_table, [(f'{r:g}', PHY.get(r, 'Unknown'), s.rates[r], percent(s.rates[r]))
                                            for r in sorted(set(PHY) | set(s.rates))])
        # In live mode the PCAP timestamps come from this same computer.
        now = time.time() if self.live else s.last
        x, y, snr = s.series(now)
        # Last five *complete* one-second bins; omit the current partial bin.
        complete = y[:-1][-5:]
        self.values['recent'].setText(fmt(sum(complete)/len(complete), 2) if complete else '—')
        self.values['aps'].setText(str(len(s.access_points)))
        n = self.window_seconds
        self.rate_curve.setData(x[-n:], y[-n:])
        self.snr_curve.setData(x[-n:], snr[-n:], connect='finite')
        if changed or self.tabs.currentIndex() == 1:
            aps = sorted(s.access_points.values(), key=lambda ap: (-ap.beacons, -ap.probe_responses, ap.bssid))
            self.ap_summary.setText(f'{len(aps)} pontos de acesso detetados')
            rows = []
            for ap in aps:
                ssid = ap.ssid if ap.ssid else '(oculto)' if ap.ssid == '' else '(não disponível)'
                age = max(0, now - ap.last) if now is not None and ap.last is not None else None
                rows.append((ssid, ap.bssid, ap.channel if ap.channel is not None else '—',
                             ap.beacons, ap.probe_responses, ap.beacon_interval_tu or '—',
                             fmt(ap.average_snr, 1), fmt(age, 1, ' s atrás')))
            self.fill_table(self.ap_table, rows)

    def update_channels(self, *_):
        self.channel_choice.clear()
        for channel in CHANNELS[self.band.currentText()]:
            self.channel_choice.addItem(f'{channel} — {frequency_mhz(channel)} MHz', channel)

    def update_controls(self):
        busy = self.process is not None or self.session_pending
        for widget in (self.band, self.channel_choice, self.gain, self.equalizer, self.start_button,
                       self.open_button, self.follow_button, self.dir_button, self.session_open):
            widget.setEnabled(not busy)
        self.stop_button.setEnabled((self.process is not None and not self.stopping) or
                                    (not busy and not self.finished))
        ready = not busy and self.finished and self.path is not None and self.path.is_file()
        self.csv_button.setEnabled(ready)
        self.wireshark_button.setEnabled(ready)
        self.correct_button.setEnabled(ready and self.known_frequency() is not None)

    def close_reader(self):
        if self.reader is not None:
            self.reader.close()
            self.reader = None

    def reset_capture(self, path, live, channel, managed=False):
        self.timer.stop()
        self.close_reader()
        self.path, self.live, self.channel = Path(path), live, channel
        self.managed = managed
        self.session = {} if managed else (load_session(path) or {})
        self.overflow = OverflowCounter()
        if not managed and isinstance(self.session.get('channel'), int) and self.session['channel'] in range(1, 197):
            self.channel = channel = self.session['channel']
        if not managed:
            self.log_text = ''
            self.diagnostic.clear()
        self.end_message = 'Captura offline concluída.'
        self.stats = ReceiverStats(history_seconds=60, equalizer=self.session.get('equalizer'))
        self.last_arrival = None
        self.finished = False
        self.started_at = time.monotonic()
        tuning = ' | Canal de receção: não indicado'
        if channel is not None:
            tuning = f' | Sintonia {"configurada" if managed else "indicada"}: canal {channel} ({frequency_mhz(channel)} MHz)'
        if not managed and self.session.get('equalizer'):
            tuning += f" | {self.session['equalizer']} | {self.session.get('rx_gain_db', '—')} dB"
        self.source.setText(f'{"EM DIRETO" if live else "OFFLINE"} | {self.path.name}{tuning}')
        self.source.setToolTip(str(self.path))
        self.status.setText('A aguardar ficheiro PCAP...' if live else 'A ler captura...')
        self.refresh(True)
        self.timer.start(250)
        self.update_controls()

    def open_capture(self, path, live, channel=None):
        if self.process is not None or self.session_pending:
            return
        self.reset_capture(path, live, channel)

    def choose_pcap(self, live):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, 'Selecionar captura', str(self.capture_dir), 'PCAP clássico (*.pcap);;Todos (*)')
        if path:
            # External PCAP cannot establish the tuned channel reliably.
            self.open_capture(path, live)

    def choose_directory(self):
        path = QtWidgets.QFileDialog.getExistingDirectory(self, 'Pasta para novas capturas', str(self.capture_dir))
        if path:
            self.capture_dir = Path(path)
            self.dir_label.setText(str(self.capture_dir))
            self.reload_sessions()

    def start_receiver(self):
        if self.process is not None or self.session_pending:
            return
        if not GRAPH.is_file() or not WORKER.is_file():
            QtWidgets.QMessageBox.warning(self, 'Ficheiro em falta',
                f'Gera primeiro o código Python da montagem (F5 no GRC):\n{GRAPH}\nConfirma também {WORKER.name}.')
            return
        try:
            self.capture_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            QtWidgets.QMessageBox.critical(self, 'Pasta inválida', str(exc))
            return
        channel = self.channel_choice.currentData()
        stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        path = self.capture_dir / f'melhorias_canal{channel}_{stamp}_{uuid4().hex[:6]}.pcap'
        self.stopping = False
        self.log_text = ''
        self.diagnostic.clear()
        self.reset_capture(path, True, channel, managed=True)
        self.session = dict(pcap=path.name, started=datetime.now().isoformat(timespec='seconds'), channel=channel,
                            frequency_mhz=frequency_mhz(channel), rx_gain_db=self.gain.value(),
                            equalizer=self.equalizer.currentText(), sample_rate=20000000)
        self.stats.equalizer = self.session['equalizer']
        self.session_pending = True
        self.source.setText(self.source.text() + f' | {self.equalizer.currentText()} | {self.gain.value()} dB')
        process = QtCore.QProcess(self)
        self.process = process
        env = QtCore.QProcessEnvironment.systemEnvironment()
        env.insert('PYTHONIOENCODING', 'utf-8')
        env.insert('PYTHONUNBUFFERED', '1')
        process.setProcessEnvironment(env)
        self.log_decoder = codecs.getincrementaldecoder('utf-8')(errors='replace')
        process.setProgram(sys.executable)
        process.setArguments(['-u', str(WORKER), '--flowgraph', str(GRAPH), '--freq',
                              str(frequency_mhz(channel)*1000000), '--rx-gain', str(self.gain.value()),
                              '--pcap-path', str(path), '--equalizer', self.equalizer.currentText()])
        process.setWorkingDirectory(str(GRAPH.parent))
        process.setProcessChannelMode(QtCore.QProcess.MergedChannels)
        process.readyReadStandardOutput.connect(self.read_process_log)
        process.errorOccurred.connect(self.process_error)
        process.finished.connect(self.process_finished)
        self.update_controls()
        self.status.setText('A iniciar o recetor...')
        process.start()

    def read_process_log(self, final=False):
        if self.process is None:
            return
        data = self.log_decoder.decode(bytes(self.process.readAllStandardOutput()), final=final)
        self.overflow.feed(data)
        self.overflow_label.setText(f'Notificações de overflow: {self.overflow.count}')
        self.log_text = (self.log_text + data)[-16000:]
        import re
        display = re.sub(r'(?<![\w])O+(?![\w])', lambda m: f'[IIO: {len(m.group())} O]', self.log_text)
        self.diagnostic.setPlainText(display)
        self.diagnostic.moveCursor(QtGui.QTextCursor.End)

    def process_error(self, error):
        if self.process is None:
            return
        message = self.process.errorString()
        self.log_text = (self.log_text + '\n[ERRO] ' + message)[-16000:]
        self.diagnostic.setPlainText(self.log_text)
        if error == QtCore.QProcess.FailedToStart:
            self.process_finished(-1, QtCore.QProcess.CrashExit)

    def stop_receiver(self):
        if self.process is None:
            if self.session_pending: return
            self.finish_capture('Leitura terminada.')
            return
        if self.stopping:
            return
        self.stopping = True
        self.update_controls()
        self.status.setText('A terminar o recetor...')
        process = self.process
        process.write(b'STOP\n')
        process.closeWriteChannel()
        QtCore.QTimer.singleShot(8000, lambda: self.force_stop(process))

    def force_stop(self, process):
        if self.process is process and process.state() != QtCore.QProcess.NotRunning:
            self.log_text += '\n[MONITOR] Paragem forçada: tempo limite excedido.\n'
            self.diagnostic.setPlainText(self.log_text)
            process.kill()

    def process_finished(self, code, exit_status):
        process = self.process
        if process is None:
            return
        self.read_process_log(final=True)
        self.process = None
        process.deleteLater()
        # Drain the final complete records in bounded batches via the timer.
        self.live = False
        self.managed = False
        self.stopping = False
        failed = code != 0 or exit_status != QtCore.QProcess.NormalExit
        self.source.setText(self.source.text().replace('EM DIRETO', 'CAPTURA TERMINADA', 1))
        self.session['exit_code'] = code
        self.session['status'] = 'erro' if failed or self.session.get('read_error') else 'terminada'
        self.end_message = ('Recetor terminou com erro (ver Diagnóstico).' if failed or self.session.get('read_error')
                            else 'Recetor parado. Captura guardada.')
        if self.finished or not self.path.is_file():
            self.finish_capture(self.end_message)
        else:
            self.poll()
        self.update_controls()

    def finish_capture(self, message):
        self.timer.stop()
        self.live = False
        self.finished = True
        self.close_reader()
        if self.session_pending and self.process is None:
            self.session_pending = False
            self.session.update(ended=datetime.now().isoformat(timespec='seconds'), frames=self.stats.count,
                                duration_pcap=self.stats.duration, snr_mean=self.stats.average_snr,
                                overflow_notifications=self.overflow.count)
            if 'incompleto' in message.lower() or 'interrompida' in message.lower():
                self.session['status'] = 'incompleta'
            if self.path.is_file():
                try:
                    save_session(self.path, self.session)
                    self.reload_sessions()
                except OSError as exc:
                    message += f' Não foi possível guardar o histórico: {exc}'
        self.refresh(True)
        self.status.setText(message)
        self.update_controls()
        if self.closing and self.process is None and not self.session_pending:
            QtCore.QTimer.singleShot(0, self.close)

    def poll(self):
        try:
            if self.reader is None:
                if self.live and not self.path.exists():
                    if not self.stopping:
                        elapsed = time.monotonic() - self.started_at
                        self.status.setText(f'A aguardar criação do PCAP ({elapsed:.0f} s)...')
                    return
                self.reader = PcapReader(self.path)
            frames = self.reader.poll(max_records=4096)
            if frames:
                self.stats.add(frames)
                self.last_arrival = time.monotonic()
            self.refresh(bool(frames))
            if not self.live:
                if not frames:
                    message = getattr(self, 'end_message', 'Captura offline concluída.')
                    self.end_message = 'Captura offline concluída.'
                    if self.reader.endian is None or self.reader.pending_bytes:
                        message += ' PCAP incompleto.'
                    self.finish_capture(message)
            elif not self.stopping:
                if self.last_arrival is None:
                    self.status.setText('A aguardar tramas no PCAP...')
                else:
                    idle = time.monotonic() - self.last_arrival
                    self.status.setText('A acompanhar o PCAP' if idle < 3 else f'Sem novas tramas há {idle:.0f} s')
        except (OSError, ValueError, RuntimeError) as exc:
            if self.process is not None:
                self.session['read_error'] = str(exc)
            self.finish_capture(f'Leitura interrompida: {exc}')
            if self.process is not None:
                self.log_text += f'\n[MONITOR] Erro de leitura: {exc}\n'
                self.diagnostic.setPlainText(self.log_text)
                self.stop_receiver()

    def known_frequency(self):
        f = self.session.get('frequency_mhz')
        if isinstance(f, int) and not isinstance(f, bool) and (2412 <= f <= 2472 or 5000 <= f <= 5900):
            return f
        # --channel is an explicit user assertion about the external capture.
        if self.channel is not None:
            return frequency_mhz(self.channel)
        return None

    def reload_sessions(self):
        self.session_rows = sessions(self.capture_dir)
        rows = []
        for path, data in self.session_rows:
            snr = None if data.get('equalizer') == 'COMB' else data.get('snr_mean')
            duration = data.get('duration_pcap')
            rows.append((data.get('started','—'), data.get('channel','—'), data.get('rx_gain_db','—'),
                         data.get('equalizer','—'), data.get('frames','—'),
                         f'{duration:.2f}' if isinstance(duration,(int,float)) else '—',
                         f'{snr:.2f}' if isinstance(snr,(int,float)) else '—',
                         data.get('overflow_notifications','—'), data.get('status','—'), path.name))
        self.fill_table(self.session_table, rows)

    def open_session(self):
        r = self.session_table.currentRow()
        if 0 <= r < len(self.session_rows) and not self.session_pending and self.process is None:
            self.open_capture(self.session_rows[r][0], False)
            self.tabs.setCurrentIndex(0)

    def save_csv(self):
        if not self.finished or self.path is None: return
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, 'Exportar estatísticas', str(self.path.with_suffix('.csv')), 'CSV (*.csv)')
        if path:
            try:
                if Path(path).suffix.lower() != '.csv': path += '.csv'
                config = dict(self.session) or {'pcap':self.path.name, 'channel':self.channel, 'frequency_mhz':self.known_frequency()}
                if config.get('equalizer') == 'COMB':
                    config['snr_mean'] = None
                    config['snr_status'] = 'indisponivel: COMB devolve 42 fixo'
                export_csv(path, self.stats, config)
                self.status.setText('Estatísticas CSV exportadas.')
            except OSError as exc: QtWidgets.QMessageBox.warning(self, 'Erro CSV', str(exc))

    def save_corrected(self):
        f = self.known_frequency()
        if f is None or not self.finished or self.path is None: return
        suggested = self.path.with_name(self.path.stem + '_radiotap.pcap')
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, 'Exportar PCAP corrigido', str(suggested), 'PCAP (*.pcap)')
        if not path: return
        if Path(path).suffix.lower() != '.pcap': path += '.pcap'
        try:
            count = corrected_pcap(self.path, path, f)
            self.status.setText(f'Cópia Radiotap corrigida: {count} tramas. SNR não incluído.')
        except (OSError, ValueError) as exc:
            QtWidgets.QMessageBox.warning(self, 'Erro na exportação', str(exc))

    def open_wireshark(self):
        if not self.finished or self.path is None: return
        exe = shutil.which('Wireshark') or shutil.which('wireshark')
        if not exe:
            exe = Path(os.environ.get('ProgramFiles', r'C:\Program Files')) / 'Wireshark' / 'Wireshark.exe'
        try:
            subprocess.Popen([str(exe), '-r', str(self.path)])
        except OSError as exc:
            QtWidgets.QMessageBox.warning(self, 'Wireshark', str(exc))

    def closeEvent(self, event):
        if self.session_pending and self.process is None:
            self.closing = True
            event.ignore()
            return
        if self.process is not None:
            self.closing = True
            self.stop_receiver()
            event.ignore()
            return
        self.timer.stop()
        self.close_reader()
        event.accept()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('pcap', nargs='?', type=Path, help='Ficheiro PCAP do GNU Radio')
    parser.add_argument('--live', action='store_true', help='Acompanhar novas tramas no ficheiro')
    parser.add_argument('--channel', type=int, choices=list(range(1,15)) + list(range(32,178)),
                        help='Canal indicado pelo utilizador; não altera a sintonia do hardware')
    args = parser.parse_args()
    if args.live and args.pcap is None:
        parser.error('--live exige um caminho PCAP; sem argumentos usa os controlos da janela.')
    app = QtWidgets.QApplication([sys.argv[0]])
    try:
        window = ReceiverMonitor(args.pcap, args.live, args.channel)
    except OSError as exc:
        QtWidgets.QMessageBox.critical(None, 'Erro ao abrir PCAP', str(exc))
        return 1
    window.show()
    return app.exec_()


if __name__ == '__main__':
    sys.exit(main())

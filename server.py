"""
Serveur de monitoring des capteurs Windows - Version complète
"""

import json
import time
import wmi  
import threading
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse
import subprocess
import os
import sys
import logging
from datetime import datetime
from collections import deque
 
# Configuration du logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler('sensor_monitor.log'),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)

# Tente d'importer les librairies nécessaires
try:
    import psutil
    PSUTIL_OK = True
    logger.info("psutil chargé avec succès")
except ImportError:
    PSUTIL_OK = False
    logger.warning("psutil non installé")

try:
    import wmi
    WMI_OK = True
    logger.info("wmi chargé avec succès")
except ImportError:
    WMI_OK = False
    logger.warning("wmi non installé")

# Cache des données capteurs
sensor_cache = {}
cache_lock = threading.Lock()

# Historique pour les graphiques (60 dernières secondes)
history = {
    'cpu': deque(maxlen=60),
    'ram': deque(maxlen=60),
    'temperatures': deque(maxlen=60)
}
history_lock = threading.Lock()

def safe_execute(func, default=None, error_msg="Erreur"):
    try:
        return func()
    except Exception as e:
        logger.error(f"{error_msg}: {str(e)}")
        return default

def get_psutil_data():
    data = {}

    if not PSUTIL_OK:
        return {"error": "psutil non installé"}

    # CPU
    try:
        cpu_freq = safe_execute(lambda: psutil.cpu_freq(), None)
        cpu_per_core = safe_execute(lambda: psutil.cpu_percent(percpu=True), [])
        
        data["cpu"] = {
            "usage_total": safe_execute(lambda: psutil.cpu_percent(interval=0.1), 0),
            "usage_per_core": cpu_per_core if cpu_per_core else [],
            "core_count_physical": safe_execute(lambda: psutil.cpu_count(logical=False), 0),
            "core_count_logical": safe_execute(lambda: psutil.cpu_count(logical=True), 0),
            "frequency_current": round(cpu_freq.current, 0) if cpu_freq else 0,
            "frequency_min": round(cpu_freq.min, 0) if cpu_freq else 0,
            "frequency_max": round(cpu_freq.max, 0) if cpu_freq else 0,
        }
    except Exception as e:
        logger.error(f"Erreur collecte CPU: {e}")
        data["cpu"] = {"error": str(e)}

    # RAM
    try:
        ram = safe_execute(lambda: psutil.virtual_memory(), None)
        swap = safe_execute(lambda: psutil.swap_memory(), None)
        
        data["memory"] = {
            "total_gb": round(ram.total / 1e9, 2) if ram else 0,
            "used_gb": round(ram.used / 1e9, 2) if ram else 0,
            "available_gb": round(ram.available / 1e9, 2) if ram else 0,
            "percent": ram.percent if ram else 0,
            "swap_total_gb": round(swap.total / 1e9, 2) if swap else 0,
            "swap_used_gb": round(swap.used / 1e9, 2) if swap else 0,
            "swap_percent": swap.percent if swap else 0,
        }
    except Exception as e:
        logger.error(f"Erreur collecte RAM: {e}")
        data["memory"] = {"error": str(e)}

    # Disques
    try:
        disks = []
        for partition in safe_execute(lambda: psutil.disk_partitions(), []):
            try:
                usage = psutil.disk_usage(partition.mountpoint)
                disks.append({
                    "device": partition.device,
                    "mountpoint": partition.mountpoint,
                    "fstype": partition.fstype,
                    "total_gb": round(usage.total / 1e9, 2),
                    "used_gb": round(usage.used / 1e9, 2),
                    "free_gb": round(usage.free / 1e9, 2),
                    "percent": usage.percent,
                })
            except Exception as e:
                logger.warning(f"Erreur sur partition {partition.device}: {e}")
                continue
        data["disks"] = disks
    except Exception as e:
        logger.error(f"Erreur collecte disques: {e}")
        data["disks"] = []

    # I/O Disques
    try:
        disk_io = safe_execute(lambda: psutil.disk_io_counters(), None)
        if disk_io:
            data["disk_io"] = {
                "read_mb": round(disk_io.read_bytes / 1e6, 2),
                "write_mb": round(disk_io.write_bytes / 1e6, 2),
            }
        else:
            data["disk_io"] = {}
    except Exception as e:
        logger.error(f"Erreur collecte I/O disques: {e}")
        data["disk_io"] = {}

    # Réseau
    try:
        net_io = safe_execute(lambda: psutil.net_io_counters(), None)
        if net_io:
            data["network"] = {
                "bytes_sent_mb": round(net_io.bytes_sent / 1e6, 2),
                "bytes_recv_mb": round(net_io.bytes_recv / 1e6, 2),
                "packets_sent": net_io.packets_sent,
                "packets_recv": net_io.packets_recv,
            }
        else:
            data["network"] = {}
    except Exception as e:
        logger.error(f"Erreur collecte réseau: {e}")
        data["network"] = {}

    # Interfaces réseau
    try:
        net_if = safe_execute(lambda: psutil.net_if_stats(), {})
        interfaces = []
        for name, stats in net_if.items():
            interfaces.append({
                "name": name,
                "isup": stats.isup if stats else False,
                "speed_mbps": stats.speed if stats else 0,
            })
        if "network" in data:
            data["network"]["interfaces"] = interfaces
    except Exception as e:
        logger.error(f"Erreur collecte interfaces réseau: {e}")

    # Batterie
    try:
        battery = safe_execute(lambda: psutil.sensors_battery(), None)
        if battery:
            data["battery"] = {
                "percent": battery.percent,
                "charging": battery.power_plugged,
                "time_left_min": round(battery.secsleft / 60) if battery.secsleft and battery.secsleft > 0 else -1,
            }
    except Exception as e:
        logger.warning(f"Erreur collecte batterie: {e}")

    return data

def get_wmi_temperatures():
    temps = []

    if not WMI_OK:
        return temps

    # Tentative via OpenHardwareMonitor
    try:
        w = wmi.WMI(namespace="root\\OpenHardwareMonitor")
        sensors = w.Sensor()
        for sensor in sensors:
            try:
                if sensor.SensorType in ("Temperature", "Fan", "Load", "Clock", "Voltage", "Power"):
                    value = round(sensor.Value, 1) if sensor.Value else 0
                    temps.append({
                        "name": sensor.Name,
                        "identifier": sensor.Identifier,
                        "type": sensor.SensorType,
                        "value": value,
                        "min": round(sensor.Min, 1) if sensor.Min else 0,
                        "max": round(sensor.Max, 1) if sensor.Max else 0,
                        "source": "OpenHardwareMonitor"
                    })
            except Exception as e:
                logger.warning(f"Erreur lecture capteur OHM: {e}")
                continue
    except Exception as e:
        logger.debug(f"OpenHardwareMonitor non disponible: {e}")

    # Tentative via LibreHardwareMonitor
    try:
        w = wmi.WMI(namespace="root\\LibreHardwareMonitor")
        sensors = w.Sensor()
        for sensor in sensors:
            try:
                if sensor.SensorType in ("Temperature", "Fan", "Load", "Clock", "Voltage", "Power"):
                    value = round(sensor.Value, 1) if sensor.Value else 0
                    temps.append({
                        "name": sensor.Name,
                        "identifier": sensor.Identifier,
                        "type": sensor.SensorType,
                        "value": value,
                        "min": round(sensor.Min, 1) if sensor.Min else 0,
                        "max": round(sensor.Max, 1) if sensor.Max else 0,
                        "source": "LibreHardwareMonitor"
                    })
            except Exception as e:
                logger.warning(f"Erreur lecture capteur LHM: {e}")
                continue
    except Exception as e:
        logger.debug(f"LibreHardwareMonitor non disponible: {e}")

    # Fallback : WMI natif Windows
    if not temps:
        try:
            w = wmi.WMI(namespace="root\\wmi")
            temperature_info = w.MSAcpi_ThermalZoneTemperature()
            for temp in temperature_info:
                try:
                    celsius = (temp.CurrentTemperature / 10.0) - 273.15
                    temps.append({
                        "name": temp.InstanceName,
                        "type": "Temperature",
                        "value": round(celsius, 1),
                        "source": "WMI_ACPI"
                    })
                except Exception as e:
                    logger.warning(f"Erreur lecture température ACPI: {e}")
                    continue
        except Exception as e:
            logger.debug(f"WMI ACPI non disponible: {e}")

    return temps

def update_history(data):
    with history_lock:
        timestamp = time.time()
        
        if 'cpu' in data and 'usage_total' in data['cpu']:
            history['cpu'].append({
                'timestamp': timestamp,
                'value': data['cpu']['usage_total']
            })
        
        if 'memory' in data and 'percent' in data['memory']:
            history['ram'].append({
                'timestamp': timestamp,
                'value': data['memory']['percent']
            })
        
        if 'hardware_sensors' in data:
            cpu_temp = None
            for sensor in data['hardware_sensors']:
                if sensor.get('type') == 'Temperature' and ('CPU' in sensor.get('name', '') or 'Core' in sensor.get('name', '')):
                    cpu_temp = sensor.get('value')
                    break
            if cpu_temp is not None:
                history['temperatures'].append({
                    'timestamp': timestamp,
                    'value': cpu_temp
                })

def collect_all_sensors():
    consecutive_errors = 0
    max_consecutive_errors = 5
    
    while True:
        try:
            data = get_psutil_data()
            data["hardware_sensors"] = get_wmi_temperatures()
            data["timestamp"] = time.time()
            data["time_str"] = datetime.now().strftime("%H:%M:%S")
            data["datetime"] = datetime.now().isoformat()
            
            update_history(data)
            
            with history_lock:
                data["history"] = {
                    "cpu": list(history['cpu']),
                    "ram": list(history['ram']),
                    "temperatures": list(history['temperatures'])
                }
            
            with cache_lock:
                sensor_cache.clear()
                sensor_cache.update(data)
            
            consecutive_errors = 0
            logger.debug("Collecte des données réussie")
            
        except Exception as e:
            consecutive_errors += 1
            logger.error(f"Erreur lors de la collecte (erreur {consecutive_errors}/{max_consecutive_errors}): {str(e)}")
            
            with cache_lock:
                sensor_cache["error"] = str(e)
                sensor_cache["timestamp"] = time.time()
            
            if consecutive_errors >= max_consecutive_errors:
                logger.error("Trop d'erreurs consécutives, pause de 5 secondes...")
                time.sleep(5)
                consecutive_errors = 0
        
        time.sleep(1)

class SensorHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        parsed = urlparse(self.path)
        
        try:
            if parsed.path == "/api/sensors":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                with cache_lock:
                    self.wfile.write(json.dumps(sensor_cache).encode())
            
            elif parsed.path == "/api/history":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                with history_lock:
                    history_data = {
                        "cpu": list(history['cpu']),
                        "ram": list(history['ram']),
                        "temperatures": list(history['temperatures'])
                    }
                self.wfile.write(json.dumps(history_data).encode())
            
            elif parsed.path == "/" or parsed.path == "/index.html":
                html_path = os.path.join(os.path.dirname(__file__), "dashboard.html")
                try:
                    with open(html_path, "r", encoding='utf-8') as f:
                        content = f.read()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(content.encode('utf-8'))
                except FileNotFoundError:
                    self.send_response(404)
                    self.end_headers()
                    self.wfile.write(b"dashboard.html non trouve")
            
            elif parsed.path == "/dashboard.css":
                css_path = os.path.join(os.path.dirname(__file__), "dashboard.css")
                try:
                    with open(css_path, "r", encoding='utf-8') as f:
                        content = f.read()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/css; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(content.encode('utf-8'))
                except FileNotFoundError:
                    self.send_response(404)
                    self.end_headers()
                    self.wfile.write(b"dashboard.css non trouve")
            
            elif parsed.path == "/health":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                health = {
                    "status": "ok",
                    "timestamp": time.time(),
                    "psutil_ok": PSUTIL_OK,
                    "wmi_ok": WMI_OK,
                    "cache_size": len(sensor_cache)
                }
                self.wfile.write(json.dumps(health).encode())
            
            else:
                self.send_response(404)
                self.end_headers()
                self.wfile.write(b'{"error": "Not found"}')
                
        except Exception as e:
            logger.error(f"Erreur dans le handler HTTP: {e}")
            self.send_response(500)
            self.end_headers()
            self.wfile.write(json.dumps({"error": str(e)}).encode())
    
    def log_message(self, format, *args):
        if 'favicon' not in str(args):
            logger.debug(f"Requête: {format % args}")

def check_dependencies():
    missing = []
    
    try:
        import psutil
        logger.info("psutil trouvé")
    except ImportError:
        missing.append("psutil")
    
    try:
        import wmi
        logger.info("wmi trouvé")
    except ImportError:
        missing.append("wmi")
    
    if missing:
        print(f"\nInstallation des dépendances manquantes: {', '.join(missing)}")
        for pkg in missing:
            try:
                subprocess.run([sys.executable, "-m", "pip", "install", pkg], check=True)
                logger.info(f"{pkg} installé")
            except subprocess.CalledProcessError as e:
                logger.error(f"Erreur installation {pkg}: {e}")
        
        if missing:
            print("\nRedémarre le script après installation.")
            sys.exit(0)

if __name__ == "__main__":
    print("=" * 55)
    print("  SENSOR MONITOR v3.0 - Interface moderne")
    print("=" * 55)
    
    check_dependencies()
    
    print("\n  Démarrage de la collecte des capteurs...")
    
    collect_thread = threading.Thread(target=collect_all_sensors, daemon=True)
    collect_thread.start()
    
    time.sleep(2)
    
    PORT = 8765
    server = HTTPServer(("0.0.0.0", PORT), SensorHandler)
    
    print(f"\n  Serveur démarré sur http://localhost:{PORT}")
    print("\n  Appuie sur Ctrl+C pour arrêter.")
    print("=" * 55)
    
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n\nArrêt du serveur...")
        server.shutdown()
        print("Serveur arrêté.")
        logger.info("Serveur arrêté normalement")   
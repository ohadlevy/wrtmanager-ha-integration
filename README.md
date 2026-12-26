# WrtManager - Home Assistant Integration

[![HACS Default](https://img.shields.io/badge/HACS-Default-41BDF5.svg)](https://hacs.xyz/)
[![GitHub Release](https://img.shields.io/github/v/release/ohadlevy/wrtmanager-ha-integration)](https://github.com/ohadlevy/wrtmanager-ha-integration/releases/latest)

A comprehensive Home Assistant integration for managing OpenWrt networks with multi-AP roaming detection, network topology visualization, and custom Lovelace cards.

![WrtManager dashboard in Home Assistant](https://raw.githubusercontent.com/ohadlevy/wrtmanager-ha-integration/screenshots/readme/dashboard.png)

*Three OpenWrt routers in one dashboard: router health with live radio channels, network topology, signal strength and roaming.*

## Features

### Network Management
- **Multi-Router Support**: Monitor and manage multiple OpenWrt access points and routers
- **Network Organization**: Automatically organize devices by OpenWrt network name
- **IEEE 802.11r Roaming**: Intelligent roaming detection for enterprise wireless setups
- **Real-time Device Tracking**: Binary sensors for device presence with rich attributes
- **WiFi Client Disconnect**: Disconnect devices from specific APs via button entities

### Device Intelligence
- **MAC OUI Identification**: Automatic device type detection using vendor databases
- **Device Correlation**: Merge WiFi, DHCP, and ARP data for complete device visibility
- **Signal Quality Monitoring**: Track signal strength and connection quality
- **Historical Tracking**: Monitor device roaming patterns and connection history

### Custom Lovelace Cards
- **Network Devices**: Devices grouped by AP with search, signal bars, and disconnect action
- **Router Health**: Memory, load average, traffic, SSIDs, and device count per router
- **Network Topology**: Visual radial layout with signal quality color coding
- **Signal Heatmap**: Signal strength list with quality filtering
- **Roaming Activity**: Live roaming event log tracking AP changes in real time
- **Interface Health**: Per-router network interface status with color-coded health indicators
- **WiFi Networks**: Global overview of all SSIDs across routers with frequency bands and security

### Security & Performance
- **HTTP ubus API**: Secure communication without SSH access required
- **Dedicated Authentication**: Uses limited-privilege `hass` user account
- **Parallel Data Collection**: Efficient scanning across multiple routers
- **Automatic Reconnection**: Robust session management and error recovery

## Prerequisites

### OpenWrt Router Requirements
- OpenWrt 21.02+ (recommended)
- `uhttpd-mod-ubus` package installed
- `rpcd` package installed (usually pre-installed)

### Home Assistant Requirements
- Home Assistant 2025.11.0+
- HACS (for easy installation)

## Installation

### Step 1: Setup OpenWrt Routers

Configure each of your OpenWrt routers from a machine (Linux or macOS) with SSH root access:

```bash
# Download the setup script
curl -sLO https://raw.githubusercontent.com/ohadlevy/wrtmanager-ha-integration/main/scripts/setup_openwrt_ha_integration.sh
chmod +x setup_openwrt_ha_integration.sh

# Run it for each router (provide router IP and hass user password)
./setup_openwrt_ha_integration.sh 192.168.1.1 MySecurePassword123
./setup_openwrt_ha_integration.sh 192.168.1.10 MySecurePassword123
# ... repeat for each router

# Alternative: Let the script prompt for password
./setup_openwrt_ha_integration.sh 192.168.1.1
# (script will ask: "Enter password for 'hass' user:")
```

**Requirements:**
- Linux or macOS machine with SSH access to your routers (`openssl` or `mkpasswd` available)
- Root SSH access to each OpenWrt router
- Internet access on routers for package installation

This script will:
- Install required packages (`uhttpd-mod-ubus`, `rpcd`)
- Create a dedicated `hass` user with limited permissions
- Configure ACL permissions for ubus access
- Set up secure authentication

### Step 2: Install Integration via HACS

WrtManager is in the HACS default list, so no custom repository is needed.

[![Open your Home Assistant instance and open WrtManager inside HACS.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=ohadlevy&repository=wrtmanager-ha-integration&category=integration)

Or manually:
1. Open HACS in Home Assistant
2. Search for **"WrtManager"** and click **"Download"**
3. **Restart Home Assistant**

Already installed it through a custom repository? Nothing to do: it keeps updating from the same releases.

HACS installs the latest stable release. Release candidates (`-rc.N`) are published as GitHub prereleases; to try one, open WrtManager in HACS, choose **Redownload**, and pick the version.

### Step 3: Configure Integration

1. Go to **Settings** → **Devices & Services**
2. Click **Add Integration**
3. Search for **WrtManager**
4. Enter your router details:
   - **Host**: Router IP address or hostname
   - **Name**: Friendly name (e.g., "Main Router")
   - **Username**: `hass` (default)
   - **Password**: Password you set during router setup
5. Repeat for additional routers in your network

## Network Architecture Support

WrtManager is designed for modern network setups including:

### Multi-AP Networks
- **IEEE 802.11r Fast Roaming**: Seamless device handoff between access points
- **Ethernet Backhaul**: Connected APs with consistent SSID mapping
- **Mesh Networks**: Support for wireless mesh configurations

### Network Segmentation
- Devices are organized by their OpenWrt network name (e.g., `lan`, `guest`, `iot`)
- Network names are automatically detected from the router configuration

### Device Types
Automatically identifies and categorizes:
- Mobile devices (phones, tablets)
- IoT switches and sensors
- Home appliances
- Network equipment
- Computers and servers
- Smart speakers
- Robot vacuums
- And more...

## Entities Created

### Binary Sensors
- **Device Presence**: `binary_sensor.{device_name}_presence`
  - State: Connected/Disconnected
  - Attributes: IP, MAC, vendor, signal strength, network, roaming info

### Sensors
- **System Monitoring**: Router uptime, memory usage, load average
- **Network Statistics**: Device counts per network and interface, signal strength per interface
- **Router Traffic**: Comprehensive network traffic monitoring with breakdown by interface type
- **Interface Health**: Per-router network interface status, IP addresses, error counts
- **SSID Status**: Binary sensors for SSID enabled/disabled state per router/area

#### Router Traffic Sensor
- **Entity**: `sensor.{router_name}_total_traffic`
- **Function**: Aggregates traffic data from all router interfaces for comprehensive network monitoring
- **Unit**: Megabytes (MB) - cumulative totals since last router reboot
- **Attributes**:
  - Total traffic breakdown: `total_download_mb`, `total_upload_mb`
  - WAN/Internet traffic: `wan_download_mb`, `wan_upload_mb`, `wan_total_mb`
  - WiFi traffic: `wifi_download_mb`, `wifi_upload_mb`, `wifi_total_mb`
  - Ethernet traffic: `ethernet_download_mb`, `ethernet_upload_mb`, `ethernet_total_mb`
  - Other interfaces traffic: `other_download_mb`, `other_upload_mb`, `other_total_mb`
  - Interface counts: `wan_interfaces`, `wifi_interfaces`, `ethernet_interfaces`, `other_interfaces`, `total_interfaces`
  - Connected devices: `total_devices`, `wifi_devices`, `ethernet_devices`
  - Router information: `router_name`, `router_host`

#### What Home Assistant Records
Attributes that change on nearly every poll are shown live but not stored in the recorder database, which keeps it small. These are traffic, packet and error counters, signal readings in dBm, memory details, the uptime breakdown, and the `interfaces` list of Interface Health. Sensor states keep their full history and long-term statistics. For the history of one client's signal, make a template sensor from its `signal_dbm` attribute.

### Buttons
- **Disconnect**: `button.{device_name}_disconnect_from_{router_name}` — Disconnect a WiFi client from a specific AP

## Configuration

### Adding Additional Routers (Optional)

**Single Router Setup**: The integration works perfectly with just one router - this covers most home setups.

**Multiple Router Setup**: If you have multiple OpenWrt routers or access points that you want to monitor:

1. **After setting up your first router** (following the steps above)
2. **To add more routers**:
   - Go to **Settings** → **Devices & Services**
   - Find your existing **WrtManager** integration
   - Click **Configure**
   - Select **Add another router**
   - Enter the additional router's details

**Benefits of Multiple Router Monitoring**:
- Devices automatically merge across routers (one device entity even if it moves between APs)
- Track roaming patterns in mesh/multi-AP setups
- Monitor different network segments (main router + guest AP, etc.)

## Custom Lovelace Cards

WrtManager ships with 7 custom Lovelace cards that auto-register on integration setup. All cards auto-discover your routers and devices from the HA device registry — no manual entity configuration needed.

| Card | Description |
|------|-------------|
| `custom:network-devices-card` | WiFi & wired devices grouped by AP with search, signal bars, cross-integration badges, and disconnect action |
| `custom:router-health-card` | Router health overview — memory, load average, traffic, SSIDs, and device count per router |
| `custom:network-topology-card` | Visual radial network topology with signal quality color coding |
| `custom:wifi-networks-card` | Global SSID table with frequency bands, encryption, and client counts across all APs |
| `custom:signal-heatmap-card` | Signal strength list with quality filter chips (Poor/Fair/Good/Excellent) |
| `custom:roaming-activity-card` | Active roamers and live roaming event log tracking AP changes in real time |
| `custom:interface-health-card` | Per-router network interface status with IP, media type, and health indicators |

### Card Gallery

<table>
<tr><td width="50%" valign="top"><b>Network Devices</b><br>WiFi and wired clients grouped by access point, with signal strength, IP, vendor and a disconnect button.<br><br><img src="https://raw.githubusercontent.com/ohadlevy/wrtmanager-ha-integration/screenshots/readme/network-devices.png" alt="Network Devices card"></td><td width="50%" valign="top"><b>Router Health</b><br>Memory, load, traffic since boot, radio channels, SSIDs and client count for each router.<br><br><img src="https://raw.githubusercontent.com/ohadlevy/wrtmanager-ha-integration/screenshots/readme/router-health.png" alt="Router Health card"></td></tr>
<tr><td width="50%" valign="top"><b>Network Topology</b><br>Which device is on which AP, colored by signal quality.<br><br><img src="https://raw.githubusercontent.com/ohadlevy/wrtmanager-ha-integration/screenshots/readme/network-topology.png" alt="Network Topology card"></td><td width="50%" valign="top"><b>WiFi Networks</b><br>Every SSID across your routers, with bands, security, and where it is on or off.<br><br><img src="https://raw.githubusercontent.com/ohadlevy/wrtmanager-ha-integration/screenshots/readme/wifi-networks.png" alt="WiFi Networks card"></td></tr>
<tr><td width="50%" valign="top"><b>Signal Heatmap</b><br>All wireless clients ranked by signal, with Poor / Fair / Good / Excellent filters.<br><br><img src="https://raw.githubusercontent.com/ohadlevy/wrtmanager-ha-integration/screenshots/readme/signal-heatmap.png" alt="Signal Heatmap card"></td><td width="50%" valign="top"><b>Interface Health</b><br>Each router's interfaces with IP, link type, errors and traffic.<br><br><img src="https://raw.githubusercontent.com/ohadlevy/wrtmanager-ha-integration/screenshots/readme/interface-health.png" alt="Interface Health card"></td></tr>
<tr><td width="50%" valign="top"><b>Roaming Activity</b><br>Devices moving between APs, as it happens.<br><br><img src="https://raw.githubusercontent.com/ohadlevy/wrtmanager-ha-integration/screenshots/readme/roaming-activity.png" alt="Roaming Activity card"></td><td width="50%"></td></tr>
</table>

### Quick Start

Add cards to any dashboard — zero config required:

```yaml
views:
  - title: Network
    cards:
      - type: custom:network-devices-card
      - type: custom:router-health-card
      - type: custom:wifi-networks-card
      - type: custom:interface-health-card
      - type: custom:signal-heatmap-card
      - type: custom:roaming-activity-card
      - type: custom:network-topology-card
```

### Card Options

```yaml
# Network Devices — optional overrides
type: custom:network-devices-card
show_offline: true
ap_order:
  - 192.168.1.1
  - 192.168.1.2
network_labels:
  lan: "Main LAN"
  guest: "Guest"

# Router Health — optional role labels
type: custom:router-health-card
router_roles:
  192.168.1.1: "Main Router"
  192.168.1.2: "AP - Bedroom"

# Roaming Activity — custom log size
type: custom:roaming-activity-card
max_log_entries: 50
```

### Full Dashboard Example

See [`examples/dashboard.yaml`](examples/dashboard.yaml) for a complete dashboard with all custom cards.

## Troubleshooting

### Connection Issues

**Authentication Failed**
```bash
# Verify hass user exists on router
ssh root@router "grep hass /etc/passwd"

# Check ACL permissions
ssh root@router "cat /usr/share/rpcd/acl.d/hass.json"
```

**Cannot Connect**
```bash
# Test HTTP ubus endpoint
curl -X POST http://router/ubus \
  -H "Content-Type: application/json" \
  -d '{"jsonrpc":"2.0","id":1,"method":"call","params":["00000000000000000000000000000000","session","login",{"username":"hass","password":"your_password"}]}'
```

### Debug Logging

Enable debug logging in Home Assistant:

```yaml
logger:
  default: info
  logs:
    custom_components.wrtmanager: debug
```

### Common Issues

1. **No devices found**: Check that wireless interfaces are active and have connected devices
2. **DHCP data missing**: Ensure main router is configured as DHCP server
3. **Roaming not detected**: Verify IEEE 802.11r is enabled and working
4. **Firmware compatibility**: Some OpenWrt versions may have different ubus interfaces

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md) for setting up a dev environment, running the tests, trying changes in a real Home Assistant, and releasing.

## Support

- **Documentation**: [GitHub Wiki](https://github.com/ohadlevy/wrtmanager-ha-integration/wiki)
- **Issues**: [GitHub Issues](https://github.com/ohadlevy/wrtmanager-ha-integration/issues)
- **Discussions**: [Home Assistant Community](https://community.home-assistant.io/)

## License

MIT License - see [LICENSE](LICENSE) for details.

## Credits

- Built for the Home Assistant community
- Inspired by existing OpenWrt integrations
- MAC OUI database provided by [nmap project](https://nmap.org/)
- Special thanks to OpenWrt developers for the excellent ubus API

---

**Note**: This integration focuses on comprehensive network management rather than basic device tracking. If you just need simple router monitoring, consider the built-in OpenWrt integrations (`ubus`, `luci`).
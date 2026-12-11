# Total Traffic Sensor

Each router gets a `sensor.{router_name}_total_traffic` sensor that adds up the
traffic of all its network interfaces. The Router Health card already shows
it; this page is for using it in your own cards, automations and templates.

- **State**: total traffic across all interfaces, in MB
- **Device class**: data size; **state class**: total increasing
- **Resets** when the router reboots or its interface counters reset

## Attributes

| Attribute | Meaning |
|-----------|---------|
| `total_download_mb`, `total_upload_mb` | All interfaces |
| `wan_download_mb`, `wan_upload_mb`, `wan_total_mb` | Internet (WAN) interfaces |
| `wifi_download_mb`, `wifi_upload_mb`, `wifi_total_mb` | WiFi interfaces |
| `ethernet_download_mb`, `ethernet_upload_mb`, `ethernet_total_mb` | Ethernet interfaces |
| `other_download_mb`, `other_upload_mb`, `other_total_mb` | Bridges, loopback and other interfaces |
| `wan_interfaces`, `wifi_interfaces`, `ethernet_interfaces`, `other_interfaces`, `total_interfaces` | Interface counts |
| `total_devices`, `wifi_devices`, `ethernet_devices` | Connected device counts |
| `router_name`, `router_host` | The router this sensor belongs to |

An attribute is `0` when the router has no interface of that type.

## Example card

Replace `YOUR_ROUTER` with your router's name (Settings → Devices → your router →
"Total Traffic").

```yaml
type: entities
title: Router Traffic
entities:
  - entity: sensor.YOUR_ROUTER_total_traffic
    name: All interfaces
  - type: attribute
    entity: sensor.YOUR_ROUTER_total_traffic
    attribute: wan_total_mb
    name: Internet
    suffix: " MB"
  - type: attribute
    entity: sensor.YOUR_ROUTER_total_traffic
    attribute: wifi_total_mb
    name: WiFi
    suffix: " MB"
```

## Example automation

```yaml
automation:
  - alias: "High internet usage"
    triggers:
      - trigger: numeric_state
        entity_id: sensor.YOUR_ROUTER_total_traffic
        attribute: wan_total_mb
        above: 1000
    actions:
      - action: notify.notify
        data:
          message: >-
            Internet traffic is at
            {{ state_attr('sensor.YOUR_ROUTER_total_traffic', 'wan_total_mb') }} MB
```

## Troubleshooting

- **All values are 0**: the router probably rebooted recently; counters start
  again from zero.
- **Sensor missing**: check the router's ACL allows `network.device status`
  (run `scripts/setup_openwrt_ha_integration.sh` again), and enable debug
  logging for `custom_components.wrtmanager`.

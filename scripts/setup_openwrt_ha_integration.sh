#!/bin/bash

# OpenWrt Home Assistant Integration Setup Script
# This script configures OpenWrt routers for WrtManager Home Assistant integration
#
# Usage: ./setup_openwrt_ha_integration.sh <router_hostname_or_ip> [password]
#
# Requirements:
# - SSH access to OpenWrt router as root
# - Router must have internet access for package installation
# - mkpasswd or openssl available on the machine running this script
#
# IMPORTANT FIXES APPLIED (based on community research):
# - Uses 'list' not 'option' syntax in UCI rpcd configuration
# - Ensures ACL role name matches rpcd configuration exactly
# - Tests both iwinfo and hostapd API methods for device discovery
# - Provides comprehensive API validation and troubleshooting

set -e

ROUTER_HOST="${1:-}"
HASS_PASSWORD="${2:-}"

if [[ -z "$ROUTER_HOST" ]]; then
    echo "Usage: $0 <router_hostname_or_ip> [hass_password]"
    echo ""
    echo "Examples:"
    echo "  $0 192.168.1.1"
    echo "  $0 main-router MySecurePassword123"
    echo ""
    echo "This script can be used for both new installations and updates."
    exit 1
fi

# Prompt for password if not provided
if [[ -z "$HASS_PASSWORD" ]]; then
    echo -n "Enter password for 'hass' user: "
    read -s HASS_PASSWORD
    echo
    if [[ -z "$HASS_PASSWORD" ]]; then
        echo "❌ Password cannot be empty"
        exit 1
    fi
fi

echo "Setting up WrtManager integration on $ROUTER_HOST..."
echo "This will configure HTTP ubus access for Home Assistant"
echo ""

# Function to run commands on router
run_on_router() {
    ssh -x root@"$ROUTER_HOST" "$1"
}

# Function to call ubus API with automatic HTTP/HTTPS handling
call_ubus_api() {
    local session_id="$1"
    local service="$2"
    local method="$3"
    local params="$4"
    local request_id="${5:-1}"

    if [ "$PROTOCOL" = "https" ]; then
        curl -s -k -X POST "${PROTOCOL}://$ROUTER_IP/ubus" \
            -H "Content-Type: application/json" \
            -d "{\"jsonrpc\":\"2.0\",\"id\":${request_id},\"method\":\"call\",\"params\":[\"${session_id}\",\"${service}\",\"${method}\",${params}]}" \
            2>/dev/null || true
    else
        curl -s -X POST "${PROTOCOL}://$ROUTER_IP/ubus" \
            -H "Content-Type: application/json" \
            -d "{\"jsonrpc\":\"2.0\",\"id\":${request_id},\"method\":\"call\",\"params\":[\"${session_id}\",\"${service}\",\"${method}\",${params}]}" \
            2>/dev/null || echo ""
    fi
}

# Test SSH connectivity first
echo "Testing SSH connectivity..."
if ! run_on_router "echo 'SSH connection successful'" >/dev/null 2>&1; then
    echo "❌ Cannot connect to $ROUTER_HOST via SSH"
    echo "Please ensure:"
    echo "  - SSH is enabled on the router"
    echo "  - You can connect as root user"
    echo "  - Network connectivity is working"
    exit 1
fi

echo "✅ SSH connection successful"

# 1. Check and install required packages
echo ""
echo "Step 1: Checking required packages..."

# Detect package manager (apk for OpenWrt 24+, opkg for older)
PKG_MANAGER=$(run_on_router "command -v apk >/dev/null 2>&1 && echo 'apk' || echo 'opkg'")
echo "Detected package manager: $PKG_MANAGER"

PACKAGES_NEEDED=$(run_on_router "
    missing_packages=''
    if [ '$PKG_MANAGER' = 'apk' ]; then
        apk info -e rpcd-mod-file >/dev/null 2>&1 || missing_packages=\$missing_packages' rpcd-mod-file'
        apk info -e uhttpd-mod-ubus >/dev/null 2>&1 || missing_packages=\$missing_packages' uhttpd-mod-ubus'
        # apk means OpenWrt 25.12+, where wireless status is only readable via luci-rpc
        apk info -e rpcd-mod-luci >/dev/null 2>&1 || missing_packages=\$missing_packages' rpcd-mod-luci'
    else
        opkg list-installed | grep -q '^rpcd-mod-file ' || missing_packages=\$missing_packages' rpcd-mod-file'
        opkg list-installed | grep -q '^uhttpd-mod-ubus ' || missing_packages=\$missing_packages' uhttpd-mod-ubus'
    fi
    echo \$missing_packages
")

if [[ -n "$PACKAGES_NEEDED" ]]; then
    echo "Installing missing packages:$PACKAGES_NEEDED"
    if [[ "$PKG_MANAGER" == "apk" ]]; then
        run_on_router "apk update && apk add$PACKAGES_NEEDED"
    else
        run_on_router "opkg update && opkg install$PACKAGES_NEEDED"
    fi
    echo "✅ Packages installed successfully"
else
    echo "✅ All required packages are already installed"
fi

# 2. Enable ubus HTTP endpoint
echo "Step 2: Checking ubus HTTP endpoint configuration..."

UBUS_ENABLED=$(run_on_router "uci get uhttpd.main.ubus_prefix 2>/dev/null || echo 'not_set'")
if [[ "$UBUS_ENABLED" != "/ubus" ]]; then
    echo "Enabling ubus HTTP endpoint..."
    run_on_router "uci set uhttpd.main.ubus_prefix='/ubus' && uci commit uhttpd"
    echo "✅ ubus HTTP endpoint enabled"
else
    echo "✅ ubus HTTP endpoint already configured"
fi

# 3. Generate password hash locally
echo "Step 3: Generating password hash..."
HASH=$(echo "$HASS_PASSWORD" | mkpasswd -m md5 -s 2>/dev/null || echo "$HASS_PASSWORD" | openssl passwd -1 -stdin 2>/dev/null || echo "x")
if [[ "$HASH" == "x" ]]; then
    echo "❌ Cannot generate password hash"
    echo "Please install either 'mkpasswd' or 'openssl' on this machine"
    echo ""
    echo "Ubuntu/Debian: sudo apt install whois"
    echo "CentOS/RHEL:   sudo yum install mkpasswd"
    echo "macOS:         brew install mkpasswd"
    exit 1
fi

# 4. Create hass user
echo "Step 4: Checking 'hass' user account..."

USER_EXISTS=$(run_on_router "grep '^hass:' /etc/passwd >/dev/null 2>&1 && echo 'yes' || echo 'no'")
if [[ "$USER_EXISTS" == "no" ]]; then
    echo "Creating 'hass' user account..."
    run_on_router "
        # Add hass user to passwd and shadow
        echo 'hass:x:10001:10001:Home Assistant ubus user:/var:/bin/false' >> /etc/passwd
        echo 'hass:$HASH:0:0:99999:7:::' >> /etc/shadow
    "
    echo "✅ User 'hass' created successfully"
else
    echo "User 'hass' already exists, updating password..."
    run_on_router "
        # Update password in shadow file
        sed -i '/^hass:/d' /etc/shadow
        echo 'hass:$HASH:0:0:99999:7:::' >> /etc/shadow
    "
    echo "✅ User 'hass' password updated"
fi

# 5. Configure rpcd for hass user
echo "Step 5: Configuring rpcd authentication..."
run_on_router "
    # Create rpcd config if it doesn't exist
    touch /etc/config/rpcd

    # Remove existing hass config
    uci delete rpcd.hass 2>/dev/null || true

    # Add hass user configuration (CRITICAL: use 'list' not 'option' for read/write)
    uci set rpcd.hass=login
    uci set rpcd.hass.username='hass'
    uci set rpcd.hass.password='$HASH'
    uci add_list rpcd.hass.read='hass'
    uci add_list rpcd.hass.write='hass'
    uci commit rpcd
"

# 6. Detect DHCP capability and create appropriate ACL permissions
echo "Step 6: Detecting DHCP capability and setting up access control permissions..."

# Check if this router has DHCP configured
DHCP_ENABLED=$(run_on_router "
    # Check if any DHCP section exists in the config
    uci show dhcp 2>/dev/null | grep -E 'dhcp\\..*=dhcp' >/dev/null && echo 'yes' || echo 'no'
")

# luci-rpc.getWirelessDevices is needed on every router: on OpenWrt 25.12+
# network.wireless.status can't be called over HTTP, so wireless status is read
# through luci-rpc instead.
if [[ "$DHCP_ENABLED" == "yes" ]]; then
    echo "DHCP detected - configuring full permissions including luci-rpc DHCP methods"
    LUCI_RPC_PERMISSION=',
                "luci-rpc": [ "getDHCPLeases", "getHostHints", "getWirelessDevices" ]'
else
    echo "No DHCP detected - configuring basic permissions"
    LUCI_RPC_PERMISSION=',
                "luci-rpc": [ "getWirelessDevices" ]'
fi

run_on_router "
    mkdir -p /usr/share/rpcd/acl.d

    cat > /usr/share/rpcd/acl.d/hass.json << 'EOF'
{
    \"hass\": {
        \"description\": \"WrtManager Home Assistant integration access\",
        \"read\": {
            \"ubus\": {
                \"hostapd.*\": [ \"get_clients\" ],
                \"iwinfo\": [ \"assoclist\", \"devices\", \"info\" ],
                \"system\": [ \"board\", \"info\" ],
                \"uci\": [ \"get\" ],
                \"network.wireless\": [ \"status\" ],
                \"network.device\": [ \"status\" ],
                \"network.interface\": [ \"dump\" ],
                \"dhcp\": [ \"ipv4leases\", \"ipv6leases\" ]$LUCI_RPC_PERMISSION
            }
        },
        \"write\": {
            \"ubus\": {
                \"session\": [ \"login\", \"access\" ],
                \"hostapd.*\": [ \"del_client\" ]
            }
        }
    }
}
EOF
"

# 7. Preserve ACL file across firmware upgrades
echo "Step 7: Adding ACL file to sysupgrade preservation list..."
run_on_router "
    if ! grep -q '/usr/share/rpcd/acl.d/hass.json' /etc/sysupgrade.conf 2>/dev/null; then
        echo '/usr/share/rpcd/acl.d/hass.json' >> /etc/sysupgrade.conf
    fi
"
echo "✅ ACL file will be preserved during firmware upgrades"

# 8. Restart services
echo "Step 8: Restarting services..."
run_on_router "/etc/init.d/rpcd restart && /etc/init.d/uhttpd restart"

# Give services time to fully restart
echo "Waiting for services to restart..."
sleep 3

# 9. Test the setup
echo "Step 9: Testing authentication and API access..."

# Use the router host/IP provided by user
ROUTER_IP="$ROUTER_HOST"

# Auto-detect HTTP vs HTTPS
echo "Auto-detecting HTTP/HTTPS protocol..."
PROTOCOL="http"

# Try HTTPS first (more secure)
HTTPS_TEST=$(curl -s -k --connect-timeout 3 -X POST "https://$ROUTER_IP/ubus" \
    -H "Content-Type: application/json" \
    -d "{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"call\",\"params\":[\"00000000000000000000000000000000\",\"session\",\"login\",{\"username\":\"hass\",\"password\":\"$HASS_PASSWORD\"}]}" \
    2>/dev/null || echo "HTTPS_FAILED")

if echo "$HTTPS_TEST" | grep -q '"ubus_rpc_session"'; then
    PROTOCOL="https"
    echo "✅ Router is using HTTPS"
else
    echo "→ HTTPS not available, using HTTP"
fi

echo "Testing $PROTOCOL ubus authentication on $ROUTER_IP..."


# Test authentication
RESPONSE=$(call_ubus_api "00000000000000000000000000000000" "session" "login" "{\"username\":\"hass\",\"password\":\"$HASS_PASSWORD\"}" 1)
if [[ -z "$RESPONSE" ]]; then
    echo "❌ Empty response from ubus API call"
    echo "   Checking if ubus endpoint is accessible..."

    # Test basic connectivity to ubus endpoint
    if curl -s --connect-timeout 5 "${PROTOCOL}://$ROUTER_IP/ubus" >/dev/null 2>&1; then
        echo "   ✅ ubus endpoint is accessible"
        echo "   ❌ Authentication request failed - check credentials or rpcd configuration"
    else
        echo "   ❌ Cannot reach ubus endpoint at ${PROTOCOL}://$ROUTER_IP/ubus"
        echo "   Check if uhttpd service is running and ubus_prefix is configured"
    fi
    RESPONSE="CURL_FAILED"
fi

if [[ "$RESPONSE" == "CURL_FAILED" ]]; then
    echo "❌ HTTP request failed - check network connectivity to $ROUTER_IP"
    echo "   Ensure router's HTTP server is accessible"
    exit 1
elif echo "$RESPONSE" | grep -q '"ubus_rpc_session"'; then
    echo "✅ Authentication successful!"
    SESSION_ID=$(echo "$RESPONSE" | sed -n 's/.*"ubus_rpc_session":"\([^"]*\)".*/\1/p')

    # Test iwinfo devices call (required for WrtManager)
    echo "Testing iwinfo devices API call..."
    TEST_RESPONSE=$(call_ubus_api "$SESSION_ID" "iwinfo" "devices" "{}" 2)
    if [[ -z "$TEST_RESPONSE" ]]; then
        TEST_RESPONSE="TEST_FAILED"
    fi

    if echo "$TEST_RESPONSE" | grep -q '"devices"'; then
        echo "✅ iwinfo devices API working!"

        # Test iwinfo assoclist on first device (comprehensive test)
        FIRST_DEVICE=$(echo "$TEST_RESPONSE" | grep -o '"[^"]*phy[^"]*"' | head -1 | tr -d '"')
        if [ -n "$FIRST_DEVICE" ]; then
            echo "Testing iwinfo assoclist on $FIRST_DEVICE..."
            ASSOC_RESPONSE=$(call_ubus_api "$SESSION_ID" "iwinfo" "assoclist" "{\"device\":\"$FIRST_DEVICE\"}" 3)

            if echo "$ASSOC_RESPONSE" | grep -q '"results"'; then
                echo "✅ iwinfo assoclist working!"
            else
                echo "⚠️  iwinfo assoclist failed - device discovery may be limited"
            fi

            # Test hostapd get_clients (official HA method)
            echo "Testing hostapd get_clients on hostapd.$FIRST_DEVICE..."
            HOSTAPD_RESPONSE=$(call_ubus_api "$SESSION_ID" "hostapd.$FIRST_DEVICE" "get_clients" "{}" 4)

            if echo "$HOSTAPD_RESPONSE" | grep -q '"clients"'; then
                echo "✅ hostapd get_clients working!"
            else
                echo "⚠️  hostapd get_clients failed - using iwinfo fallback"
            fi
        fi
    else
        echo "⚠️  iwinfo API call failed - check wireless configuration"
        echo "   This may affect device discovery in WrtManager"
    fi

    # Test DHCP leases call using the same conditional method as our integration
    echo "Testing DHCP leases API call..."
    if [[ "$DHCP_ENABLED" == "yes" ]]; then
        # First try luci-rpc method (should work now with new permissions)
        echo "Testing luci-rpc.getDHCPLeases (preferred method)..."
        DHCP_RESPONSE=$(call_ubus_api "$SESSION_ID" "luci-rpc" "getDHCPLeases" "{\"family\":4}" 5)

        if echo "$DHCP_RESPONSE" | grep -q '"dhcp_leases"'; then
            echo "✅ luci-rpc DHCP API working!"
            LEASE_COUNT=$(echo "$DHCP_RESPONSE" | grep -o '"dhcp_leases":\[' | wc -l)
            if [[ "$LEASE_COUNT" -gt 0 ]]; then
                echo "   Found DHCP lease data - device IP/hostname resolution available!"
            fi
        else
            echo "⚠️  luci-rpc failed, testing fallback dhcp.ipv4leases..."
            FALLBACK_RESPONSE=$(call_ubus_api "$SESSION_ID" "dhcp" "ipv4leases" "{}" 6)
            if echo "$FALLBACK_RESPONSE" | grep -q '"device"'; then
                echo "✅ Fallback DHCP API working!"
            else
                echo "⚠️  Both DHCP methods failed - IP/hostname resolution may be limited"
            fi
        fi
    else
        echo "ℹ️  No DHCP configured on this router (Access Point mode)"
        echo "   Device IP addresses will be detected from other routers"
    fi

    # Test network.interface.dump (needed for wired client subnet mapping)
    echo "Testing network.interface.dump API call..."
    IFACE_RESPONSE=$(call_ubus_api "$SESSION_ID" "network.interface" "dump" "{}" 7)
    if echo "$IFACE_RESPONSE" | grep -q '"interface"'; then
        echo "✅ network.interface.dump working!"
    else
        echo "⚠️  network.interface.dump failed - wired client network detection may be limited"
    fi

    # Test luci-rpc.getHostHints (needed for wired client discovery)
    if [[ "$DHCP_ENABLED" == "yes" ]]; then
        echo "Testing luci-rpc.getHostHints API call..."
        HINTS_RESPONSE=$(call_ubus_api "$SESSION_ID" "luci-rpc" "getHostHints" "{}" 8)
        if echo "$HINTS_RESPONSE" | grep -q '"result"'; then
            echo "✅ luci-rpc.getHostHints working!"
        else
            echo "⚠️  luci-rpc.getHostHints failed - wired client discovery may be limited"
        fi
    fi

else
    echo "❌ Authentication failed"
    echo "Response: $RESPONSE"
    echo ""
    echo "Troubleshooting:"
    echo "  - Check that uhttpd and rpcd services are running"
    echo "  - Verify password was set correctly"
    echo "  - Check /tmp/log/messages on router for errors"
    exit 1
fi

echo ""
echo "🎉 Setup completed successfully!"
echo ""
echo "Router configuration summary:"
echo "  Router: $ROUTER_HOST"
echo "  Username: hass"
echo "  Password: [configured]"
echo "  Protocol: $(echo "$PROTOCOL" | tr '[:lower:]' '[:upper:]')"
echo "  ubus endpoint: ${PROTOCOL}://$ROUTER_HOST/ubus"
echo ""
echo "To configure this router in WrtManager:"
echo "  1. Add the WrtManager integration in Home Assistant"
echo "  2. Enter the following details:"
echo "     Host: $ROUTER_HOST"
echo "     Username: hass"
echo "     Password: $HASS_PASSWORD"
echo ""
echo "Important notes:"
echo "  • This configuration persists across router reboots and firmware upgrades"
echo "  • The ACL file is preserved via /etc/sysupgrade.conf"
if [[ "$PKG_MANAGER" == "apk" ]]; then
    echo "  • After firmware upgrades, you may need to reinstall packages: apk add uhttpd-mod-ubus rpcd-mod-file"
else
    echo "  • After firmware upgrades, you may need to reinstall packages: opkg install uhttpd-mod-ubus rpcd-mod-file"
fi
echo "  • For multiple routers, run this script on each one"
echo "  • Consider using a stronger password for production"

echo ""
echo "Next steps:"
echo "  1. Install WrtManager via HACS in Home Assistant"
echo "  2. Add integration: Settings → Devices & Services → Add Integration"
echo "  3. Search for 'WrtManager' and configure your routers"
//go:build windows

package system

import (
	"fmt"
	"os"
	"testing"
)

func TestWindowsProxyRestoreAndExternalChanges(t *testing.T) {
	for _, external := range []bool{false, true} {
		t.Run(fmt.Sprint(external), func(t *testing.T) {
			t.Setenv("MP_ARCHIVE_DATA", t.TempDir())
			oldReg := regRun
			oldNotify := notifyProxyChange
			defer func() {
				regRun = oldReg
				notifyProxyChange = oldNotify
			}()
			notified := 0
			notifyProxyChange = func() { notified++ }

			reg := map[string]string{
				"ProxyEnable": "0x1",
				"ProxyServer": "proxy.company:8080",
			}
			regRun = func(args ...string) ([]byte, error) {
				switch args[0] {
				case "query":
					key := args[3]
					val, ok := reg[key]
					if !ok {
						return []byte("ERROR: The system was unable to find the specified registry key or value."), fmt.Errorf("not found")
					}
					kind := "REG_SZ"
					if key == "ProxyEnable" {
						kind = "REG_DWORD"
					}
					return []byte(fmt.Sprintf("\n%s\n    %s    %s    %s\n", args[1], key, kind, val)), nil
				case "add":
					key := args[3]
					val := args[7]
					if key == "ProxyEnable" {
						if val == "1" {
							val = "0x1"
						} else {
							val = "0x0"
						}
					}
					reg[key] = val
					return []byte("The operation completed successfully."), nil
				case "delete":
					delete(reg, args[3])
					return []byte("The operation completed successfully."), nil
				}
				return nil, fmt.Errorf("unexpected args: %v", args)
			}

			owner := ProxySettings{Hostname: "127.0.0.1", Port: "2233"}
			if err := enable_proxy(owner); err != nil {
				t.Fatal(err)
			}
			if reg["ProxyServer"] != "127.0.0.1:2233" || reg["ProxyEnable"] != "0x1" {
				t.Fatalf("unexpected enabled state: %v", reg)
			}
			if external {
				reg["ProxyServer"] = "127.0.0.1:7897"
			}
			if err := disable_proxy(owner); err != nil {
				t.Fatal(err)
			}
			if external {
				if reg["ProxyServer"] != "127.0.0.1:7897" {
					t.Fatalf("overwrote external proxy: %v", reg)
				}
			} else {
				if reg["ProxyServer"] != "proxy.company:8080" || reg["ProxyEnable"] != "0x1" {
					t.Fatalf("failed to restore previous proxy: %v", reg)
				}
			}
			if notified == 0 {
				t.Fatal("expected WinINet refresh notification")
			}
			if _, err := os.Stat(snapshotPath()); !os.IsNotExist(err) {
				t.Fatal("snapshot not cleared")
			}
		})
	}
}

//go:build windows

package system

import (
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"
)

const internetSettingsRegPath = `HKCU\Software\Microsoft\Windows\CurrentVersion\Internet Settings`

var (
	modWininet         = syscall.NewLazyDLL("wininet.dll")
	procInternetSetOpt = modWininet.NewProc("InternetSetOptionW")
)

var regRun = func(args ...string) ([]byte, error) {
	cmd := exec.Command("reg", args...)
	cmd.SysProcAttr = &syscall.SysProcAttr{HideWindow: true}
	return cmd.CombinedOutput()
}

var notifyProxyChange = func() {
	const (
		internetOptionSettingsChanged = 39
		internetOptionRefresh         = 37
	)
	_, _, _ = procInternetSetOpt.Call(0, internetOptionSettingsChanged, 0, 0)
	_, _, _ = procInternetSetOpt.Call(0, internetOptionRefresh, 0, 0)
}

type winProxyState struct {
	Enabled   bool
	Server    string
	HasServer bool
}

type winProxySnapshot struct {
	Previous winProxyState
	Owner    ProxySettings
}

func snapshotPath() string {
	if d := os.Getenv("MP_ARCHIVE_DATA"); d != "" {
		return filepath.Join(d, "proxy-snapshot.json")
	}
	h, _ := os.UserHomeDir()
	return filepath.Join(h, ".config", "mp-article-batch-downloader", "proxy-snapshot.json")
}

func isOwnedWinProxy(state winProxyState, owner ProxySettings) bool {
	if !state.HasServer || strings.TrimSpace(state.Server) == "" {
		return false
	}
	host, port, err := parse_proxy_server_value(state.Server)
	if err != nil {
		return false
	}
	return host == owner.Hostname && port == owner.Port
}

func readWinProxyState() (winProxyState, error) {
	var state winProxyState
	enableVal, exists, err := read_reg_value_exists(internetSettingsRegPath, "ProxyEnable")
	if err != nil {
		return state, err
	}
	if exists && enableVal != "" {
		enabled, err := parse_reg_dword(enableVal)
		if err != nil {
			return state, err
		}
		state.Enabled = enabled != 0
	}
	serverVal, serverExists, err := read_reg_value_exists(internetSettingsRegPath, "ProxyServer")
	if err != nil {
		return state, err
	}
	state.HasServer = serverExists
	state.Server = serverVal
	return state, nil
}

func applyWinProxyState(state winProxyState) error {
	enableStr := "0"
	if state.Enabled {
		enableStr = "1"
	}
	if state.HasServer {
		if out, err := regRun("add", internetSettingsRegPath, "/v", "ProxyServer", "/t", "REG_SZ", "/d", state.Server, "/f"); err != nil {
			return fmt.Errorf("设置代理地址失败，%s", string(out))
		}
	} else {
		// 原配置不存在 ProxyServer，恢复时删除该键值（若已不存在则忽略）
		_, _ = regRun("delete", internetSettingsRegPath, "/v", "ProxyServer", "/f")
	}
	if out, err := regRun("add", internetSettingsRegPath, "/v", "ProxyEnable", "/t", "REG_DWORD", "/d", enableStr, "/f"); err != nil {
		return fmt.Errorf("设置系统代理开关失败，%s", string(out))
	}
	notifyProxyChange()
	return nil
}

func restoreSnapshot() error {
	b, err := os.ReadFile(snapshotPath())
	if os.IsNotExist(err) {
		return nil
	}
	if err != nil {
		return err
	}
	var snap winProxySnapshot
	if err = json.Unmarshal(b, &snap); err != nil {
		return err
	}
	cur, err := readWinProxyState()
	if err != nil {
		return err
	}
	// 仅在当前代理仍指向本工具时才恢复快照，不覆盖其他代理软件的修改。
	if isOwnedWinProxy(cur, snap.Owner) {
		if err = applyWinProxyState(snap.Previous); err != nil {
			return err
		}
	}
	return os.Remove(snapshotPath())
}

func enable_proxy(args ProxySettings) error {
	args = merge_default_settings(args)
	if err := restoreSnapshot(); err != nil {
		return err
	}
	prev, err := readWinProxyState()
	if err != nil {
		return err
	}
	// 若上次异常退出遗留了本工具代理，检测端口决定报错或按未启用处理。
	if isOwnedWinProxy(prev, args) {
		conn, dialErr := net.DialTimeout("tcp", net.JoinHostPort(args.Hostname, args.Port), 300*time.Millisecond)
		if dialErr != nil {
			prev.Enabled = false
		} else {
			conn.Close()
			return fmt.Errorf("代理端口已被占用")
		}
	}
	snap := winProxySnapshot{Previous: prev, Owner: args}
	b, _ := json.Marshal(snap)
	if err = os.MkdirAll(filepath.Dir(snapshotPath()), 0700); err != nil {
		return err
	}
	if err = os.WriteFile(snapshotPath(), b, 0600); err != nil {
		return err
	}
	desired := winProxyState{
		Enabled:   true,
		HasServer: true,
		Server:    fmt.Sprintf("%v:%v", args.Hostname, args.Port),
	}
	if err = applyWinProxyState(desired); err != nil {
		_ = restoreSnapshot()
		return err
	}
	return nil
}

func disable_proxy(args ProxySettings) error {
	return restoreSnapshot()
}

func fetch_cur_proxy(args ProxySettings) (*ProxySettings, error) {
	state, err := readWinProxyState()
	if err != nil || !state.Enabled || state.Server == "" {
		return nil, err
	}
	host, port, err := parse_proxy_server_value(state.Server)
	if err != nil {
		return nil, err
	}
	if host == "" || port == "" {
		return nil, nil
	}
	return &ProxySettings{
		Hostname: host,
		Port:     port,
	}, nil
}

func get_network_interfaces() (*HardwarePort, error) {
	return nil, errors.New("not support")
}

func read_reg_value_exists(path string, name string) (string, bool, error) {
	output, err := regRun("query", path, "/v", name)
	if err != nil {
		outputText := string(output)
		lower := strings.ToLower(outputText)
		if strings.Contains(lower, "unable to find") || strings.Contains(outputText, "找不到") || strings.Contains(outputText, "无法找到") {
			return "", false, nil
		}
		return "", false, fmt.Errorf("读取系统代理失败，%v", outputText)
	}
	for _, line := range strings.Split(string(output), "\n") {
		trimmed := strings.TrimSpace(line)
		if !strings.HasPrefix(trimmed, name) {
			continue
		}
		rest := strings.TrimSpace(trimmed[len(name):])
		for _, regType := range []string{"REG_SZ", "REG_DWORD", "REG_EXPAND_SZ"} {
			if strings.HasPrefix(rest, regType) {
				val := strings.TrimSpace(rest[len(regType):])
				return val, true, nil
			}
		}
		fields := strings.Fields(trimmed)
		if len(fields) >= 3 {
			return fields[len(fields)-1], true, nil
		}
	}
	return "", false, nil
}

func parse_reg_dword(value string) (int64, error) {
	num, err := strconv.ParseInt(strings.TrimSpace(value), 0, 64)
	if err != nil {
		return 0, fmt.Errorf("解析系统代理开关失败: %v", err)
	}
	return num, nil
}

func parse_proxy_server_value(value string) (string, string, error) {
	raw := strings.TrimSpace(value)
	if raw == "" {
		return "", "", nil
	}
	parts := strings.Split(raw, ";")
	candidate := pick_proxy_candidate(parts, "http=")
	if candidate == "" {
		candidate = pick_proxy_candidate(parts, "https=")
	}
	if candidate == "" {
		for _, part := range parts {
			part = strings.TrimSpace(part)
			if idx := strings.Index(part, "="); idx >= 0 {
				candidate = strings.TrimSpace(part[idx+1:])
				break
			}
		}
	}
	if candidate == "" {
		candidate = raw
	}
	return split_host_port(candidate)
}

func pick_proxy_candidate(parts []string, prefix string) string {
	for _, part := range parts {
		part = strings.TrimSpace(part)
		if strings.HasPrefix(strings.ToLower(part), prefix) {
			return strings.TrimSpace(part[len(prefix):])
		}
	}
	return ""
}

func split_host_port(value string) (string, string, error) {
	candidate := strings.TrimSpace(value)
	if candidate == "" {
		return "", "", nil
	}
	if strings.HasPrefix(candidate, "[") {
		host, port, err := net.SplitHostPort(candidate)
		if err != nil {
			return "", "", fmt.Errorf("解析系统代理地址失败: %v", err)
		}
		return host, port, nil
	}
	idx := strings.LastIndex(candidate, ":")
	if idx <= 0 || idx == len(candidate)-1 {
		return "", "", fmt.Errorf("解析系统代理地址失败: %s", candidate)
	}
	return candidate[:idx], candidate[idx+1:], nil
}

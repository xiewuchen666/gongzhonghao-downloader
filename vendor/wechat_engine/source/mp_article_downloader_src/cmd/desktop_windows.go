//go:build windows

package cmd

import (
	"context"
	"os"
	"strconv"
	"syscall"

	"github.com/spf13/cobra"
	"mp_article_batch_downloader/pkg/system"
)

func init() {
	root_cmd.AddCommand(&cobra.Command{Use: "desktop-recover", RunE: func(cmd *cobra.Command, args []string) error {
		return system.DisableProxy(system.ProxySettings{})
	}})
}

// watchDesktopParent 监听宿主桌面进程退出，防止主程序异常崩溃后代理残留。
func watchDesktopParent(ctx context.Context, stop context.CancelFunc) {
	pid, err := strconv.Atoi(os.Getenv("MP_ARCHIVE_PARENT"))
	if err != nil || pid <= 0 {
		return
	}
	const synchronizeAccess = 0x00100000
	handle, err := syscall.OpenProcess(synchronizeAccess, false, uint32(pid))
	if err != nil {
		// 父进程已不存在，立即触发关闭与代理恢复。
		stop()
		return
	}
	go func() {
		defer syscall.CloseHandle(handle)
		done := make(chan struct{})
		go func() {
			_, _ = syscall.WaitForSingleObject(handle, syscall.INFINITE)
			close(done)
		}()
		select {
		case <-ctx.Done():
			return
		case <-done:
			stop()
		}
	}()
}

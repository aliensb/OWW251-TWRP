#!/system/bin/sh
#
# OPPO Watch X2 (OWW251) - TWRP 防卡死/防循环安全看门狗
# 作用：
#   1. 启动 3 秒后（待 TWRP 读取完 --fastboot 等启动参数）自动清除 /misc 分区的
#      boot-recovery / boot-fastboot BCB 标记，保证哪怕 TWRP 冻屏卡死，长按强启也
#      一定会回到正常系统而不是再次掉回 recovery。
#   2. 监控 recovery 进程：若非 fastbootd 模式下连续崩溃重启 >= 3 次（或始终拉不起来），
#      立即清零 BCB、停止 recovery 并自动重启回正常 Android 系统。
#   3. 若 recovery 稳定运行满 16 秒，看门狗自动退出，不常驻耗电。

LOG=/tmp/recovery_watchdog.log

log() {
    echo "I:watchdog::$*" >> "$LOG"
}

clear_bcb() {
    misc=""
    if [ -e /dev/block/bootdevice/by-name/misc ]; then
        misc=/dev/block/bootdevice/by-name/misc
    elif [ -e /dev/block/by-name/misc ]; then
        misc=/dev/block/by-name/misc
    fi
    [ -n "$misc" ] || return 0

    hdr=$(dd if="$misc" bs=1 count=32 2>/dev/null | tr -cd 'A-Za-z0-9_-')
    case "$hdr" in
        boot-recovery*|boot-fastboot*)
            dd if=/dev/zero of="$misc" bs=1 count=2048 conv=notrunc 2>/dev/null
            sync
            log "Cleared BCB ($hdr) in $misc"
            ;;
    esac
}

is_fastboot_mode() {
    cfg=$(getprop sys.usb.config)
    fb=$(getprop init.svc.fastbootd)
    [ "$cfg" = "fastboot" ] || [ "$fb" = "running" ]
}

escape_to_system() {
    reason="$1"
    log "Triggering safe reboot to normal system: $reason"
    clear_bcb
    stop recovery 2>/dev/null || true
    sync
    setprop sys.powerctl "reboot"
    sleep 2
    reboot
    exit 0
}

log "Started recovery_watchdog"

# 等待 3 秒，确保 TWRP startupArgs 先读完 BCB 中的 --fastboot 等参数
sleep 3
clear_bcb

last_pid=""
stable_ticks=0
crash_events=0

while [ "$stable_ticks" -lt 8 ]; do
    if is_fastboot_mode; then
        log "fastbootd mode detected, watchdog exiting"
        exit 0
    fi

    tw_cnt=$(getprop twrp.crash_counter)
    case "$tw_cnt" in
        ''|*[!0-9]*) ;;
        *)
            if [ "$tw_cnt" -ge 3 ]; then
                escape_to_system "twrp.crash_counter=$tw_cnt"
            fi
            ;;
    esac

    set -- $(pidof recovery 2>/dev/null)
    cur_pid="$1"
    if [ -z "$cur_pid" ]; then
        crash_events=$((crash_events + 1))
        stable_ticks=0
        log "recovery not running (crash_events=$crash_events)"
    elif [ -n "$last_pid" ] && [ "$cur_pid" != "$last_pid" ]; then
        crash_events=$((crash_events + 1))
        stable_ticks=0
        log "recovery restarted: $last_pid -> $cur_pid (crash_events=$crash_events)"
        last_pid="$cur_pid"
    else
        last_pid="$cur_pid"
        stable_ticks=$((stable_ticks + 1))
    fi

    if [ "$crash_events" -ge 3 ]; then
        escape_to_system "recovery crash loop (events=$crash_events)"
    fi

    # 兜底：若非 fastbootd 模式下 USB gadget 意外掉线（sys.usb.state 为空或 none），自动切回纯 adb
    usb_st=$(getprop sys.usb.state)
    if [ -z "$usb_st" ] || [ "$usb_st" = "none" ]; then
        log "USB state empty/none, restoring adb"
        setprop sys.usb.config adb
    fi

    sleep 2
done

log "recovery healthy (pid=$last_pid), watchdog exiting"
exit 0

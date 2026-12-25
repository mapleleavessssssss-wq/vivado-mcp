## vivado-mcp TCL server（注入到 Vivado 的 init.tcl 中运行）
##
## 协议（length-prefix framing，不用 sentinel，简洁可靠）：
##   请求:  [4 字节 big-endian 长度][UTF-8 编码的 Tcl 命令]
##   响应:  [4 字节 big-endian 长度][UTF-8 编码的 JSON：{"rc":<int>,"output":"<string>"}]
##
## 端口策略（B 方案 / 端口精确化）：
##   - 若 Python 注入了 `set ::VMCP_PORT_PREF <port>`，绑这个**确切端口**，绑不上就退出
##     （绝不静默滑到别人的端口 → 杜绝"新 Vivado 监听在没人连的端口=孤儿"）。
##     Python 端在 spawn 前已用 socket.bind(("",0)) 抢一个空闲端口号再释放注入进来。
##   - 若 VMCP_PORT_PREF 未定义（老 install 的 init.tcl 手动启动），
##     fallback DEFAULT_PORT=9999 单端口绑 —— 保证外部 attach / list_sessions probe 不被破坏。
## 端口占用守卫：catch socket 失败后静默退出
## 模式守卫：只在 GUI 模式启动，init 阶段推迟到事件循环再判（见文件末尾）
## Tcl 8.5 兼容（Vivado 2019.1 使用 Tcl 8.5）

namespace eval ::vmcp {
    # 默认端口；可被注入前的 `set ::VMCP_PORT_PREF <port>` 覆盖为确切目标端口
    variable DEFAULT_PORT 9999
    # 本脚本会被多次 source（init.tcl 一次、MCP 的 -source 一次，用户也可能手动再来一次），
    # 状态变量只在不存在时初始化：清空 server_sock 就再也关不掉旧端口
    variable active_port
    if {![info exists active_port]} { set active_port 0 }
    variable server_sock
    if {![info exists server_sock]} { set server_sock {} }
}

## JSON 字符串转义：只处理 {"rc", "output"} 两字段够用
## Tcl 8.5 没有内置 JSON，手写简单编码
## JSON 标准要求 U+0000..U+001F 控制字符**全部**转义：Vivado 输出可能混入
## ESC(0x1B 等 ANSI 序列)/VT 等裸控制字符，漏转会让 Python 端 json.loads
## 直接抛 "Invalid control character" 丢掉整条命令结果。
## 映射表在脚本加载时生成一次（string map 单遍替换，不会二次转义）。
namespace eval ::vmcp {
    variable JSON_ESC_MAP [list \
        "\\" "\\\\" \
        "\"" "\\\"" \
        "\n" "\\n" \
        "\r" "\\r" \
        "\t" "\\t" \
        "\b" "\\b" \
        "\f" "\\f" \
    ]
    # 其余 0x00-0x1F 一律 \u00XX；0x08-0x0A / 0x0C-0x0D 已有可读映射，跳过
    for {set __i 0} {$__i < 32} {incr __i} {
        if {$__i == 8 || $__i == 9 || $__i == 10 || $__i == 12 || $__i == 13} {
            continue
        }
        lappend JSON_ESC_MAP [format %c $__i] [format "\\u%04x" $__i]
    }
    unset __i
}

proc ::vmcp::json_escape {s} {
    variable JSON_ESC_MAP
    return [string map $JSON_ESC_MAP $s]
}

## 发送响应：[4 字节长度][JSON payload]
proc ::vmcp::send_response {chan rc output} {
    set escaped [::vmcp::json_escape $output]
    set json "\{\"rc\":$rc,\"output\":\"$escaped\"\}"
    # UTF-8 编码
    set bytes [encoding convertto utf-8 $json]
    set len [string length $bytes]
    # big-endian 4 字节长度
    puts -nonewline $chan [binary format I $len]
    puts -nonewline $chan $bytes
    flush $chan
}

## 读取 4 字节长度头 + payload。返回 [list 1 <命令>]（UTF-8 解码），
## 连接关闭或出错时返回 [list 0 ""]。长度 0 是空命令，不是连接异常
proc ::vmcp::read_request {chan} {
    # 阻塞读 4 字节长度
    set hdr [read $chan 4]
    if {[string length $hdr] != 4} {
        return [list 0 ""]
    }
    binary scan $hdr I len
    if {$len < 0 || $len > 10485760} {
        # 非法长度或超过 10MB，视为连接异常
        return [list 0 ""]
    }
    # 按长度读 payload
    set payload_bytes [read $chan $len]
    if {[string length $payload_bytes] != $len} {
        return [list 0 ""]
    }
    return [list 1 [encoding convertfrom utf-8 $payload_bytes]]
}

## 捕获 puts 到 stdout 的输出：和 subprocess 模式保持协议一致
## （否则 diagnostic / poll 等依赖 puts VMCP_XXX 的内部命令在 TCP 模式下拿不到输出）
namespace eval ::vmcp {
    # 通过 run_tcl 重新 source 本脚本时，正有一条命令在执行，下面三个都不能清掉
    variable captured_buf
    if {![info exists captured_buf]} { set captured_buf "" }
    # 正在执行命令时为 1；这期间收到的其他请求先记在 waiting_chans，执行完再处理
    variable executing
    if {![info exists executing]} { set executing 0 }
    variable waiting_chans
    if {![info exists waiting_chans]} { set waiting_chans [list] }

    # captured_puts 平时叫这个名字，执行命令期间被改名成 ::puts（见 exec_with_capture）。
    # 命令执行期间 source 时要更新的是 ::puts；多建一个 captured_puts，命令结束时改不回名字，
    # 之后每条命令都会失败
    variable puts_proc ::vmcp::captured_puts
    if {[llength [info commands ::__orig_puts]]} {
        if {[llength [info commands ::vmcp::captured_puts]]} {
            # 两个都在：旧版脚本已经出过上面的问题，把 puts 恢复原样
            rename ::puts {}
            rename ::__orig_puts ::puts
        } else {
            set puts_proc ::puts
        }
    }
}

## puts 拦截 proc。rename 后会在 global namespace 被调用，
## 因此变量引用必须用绝对路径 ::vmcp::captured_buf（不用 variable 指令）
proc $::vmcp::puts_proc {args} {
    # puts 签名：puts ?-nonewline? ?channelId? string
    set nonewline 0
    set idx 0
    if {[lindex $args $idx] eq "-nonewline"} {
        set nonewline 1
        incr idx
    }
    set remaining [lrange $args $idx end]
    set chan "stdout"
    set text ""
    if {[llength $remaining] >= 2} {
        set chan [lindex $remaining 0]
        set text [lindex $remaining 1]
    } elseif {[llength $remaining] == 1} {
        set text [lindex $remaining 0]
    }

    # GUI 进程不一定有 stderr，写不进去不算命令失败
    if {$chan eq "stderr"} {
        catch {eval ::__orig_puts $args}
        return ""
    }
    # 用户打开的 channel 透传原 puts。写入失败（磁盘满、channel 只读或已关闭）必须报错，
    # 否则写文件的命令没写进去也会返回成功
    if {$chan ne "stdout"} {
        return [eval ::__orig_puts $args]
    }

    # stdout → 捕获到全局 buffer（绝对路径引用）
    append ::vmcp::captured_buf $text
    if {!$nonewline} {
        append ::vmcp::captured_buf "\n"
    }
    # 模仿原生 puts：返回空字符串（否则会把 append 的结果当 return value 造成重复）
    return ""
}

## 执行用户 Tcl 命令并同时捕获 puts 输出
## 返回: [list $rc $merged_output]
proc ::vmcp::exec_with_capture {cmd} {
    # 用绝对路径设置，避免 namespace 陷阱
    set ::vmcp::captured_buf ""

    # 安装 puts 拦截
    rename ::puts ::__orig_puts
    rename ::vmcp::captured_puts ::puts

    set rc [catch {uplevel #0 $cmd} ret __opts]
    # 顶层 return 的返回码是 2，但和 source 文件一样算正常结束；
    # return -code error 的真实结果在 -code 里，仍是错误
    if {$rc == 2} {
        set rc [dict get $__opts -code]
    }

    # 恢复原 puts
    rename ::puts ::vmcp::captured_puts
    rename ::__orig_puts ::puts

    # 合并：puts 捕获的 stdout + 命令返回值
    set merged $::vmcp::captured_buf
    if {$ret ne ""} {
        if {$merged ne "" && [string index $merged end] ne "\n"} {
            append merged "\n"
        }
        append merged $ret
    }
    return [list $rc $merged]
}

## 客户端可读事件回调
proc ::vmcp::on_readable {chan} {
    variable executing
    variable waiting_chans

    # 命令里调用 update / vwait 时，事件循环会在它执行中途跑到这里。puts 已被替换，
    # 不能嵌套执行：先不读这个连接，等当前命令结束再处理，请求留在 socket 缓冲区里
    if {$executing} {
        fileevent $chan readable {}
        lappend waiting_chans $chan
        return
    }

    if {[eof $chan] || [catch {fblocked $chan} blocked]} {
        catch {close $chan}
        return
    }

    foreach {ok cmd} [::vmcp::read_request $chan] break
    if {!$ok} {
        catch {close $chan}
        return
    }
    if {$cmd eq ""} {
        if {[catch {::vmcp::send_response $chan 1 "vivado-mcp: empty command"}]} {
            catch {close $chan}
        }
        return
    }

    # 带 puts 捕获的 eval
    set executing 1
    set failed [catch {::vmcp::exec_with_capture $cmd} result]
    set executing 0
    set waiting $waiting_chans
    set waiting_chans [list]
    foreach other $waiting {
        catch {fileevent $other readable [list ::vmcp::on_readable $other]}
    }
    if {$failed} {
        set result [list 1 "vivado-mcp: $result"]
    }
    set rc [lindex $result 0]
    set output [lindex $result 1]

    # 发送响应
    if {[catch {::vmcp::send_response $chan $rc $output} err]} {
        catch {close $chan}
    }
}

## 新连接到达
proc ::vmcp::on_accept {chan addr port} {
    # 切换为阻塞二进制模式，便于精确按字节读取
    fconfigure $chan -translation binary -buffering none -blocking 1
    # 但注册可读事件要非阻塞，否则 fileevent 不会触发
    # 做法：on_readable 里用阻塞 read，靠 fileevent 唤醒
    fileevent $chan readable [list ::vmcp::on_readable $chan]
}

## 绑**确切端口**启动 server，绑不上就退出（B 方案 / 端口精确化）。
## 端口来自 ::VMCP_PORT_PREF（Python spawn 前注入的确切空闲端口）；
## 未注入时 fallback DEFAULT_PORT=9999 单端口绑（老 install）。
## 不再做"池滑动"——占用即退，绝不静默滑到别人的端口造成孤儿。
proc ::vmcp::start {} {
    variable DEFAULT_PORT
    variable active_port
    variable server_sock

    set port $DEFAULT_PORT
    if {[info exists ::VMCP_PORT_PREF]} {
        set port $::VMCP_PORT_PREF
    }

    ## 重入守卫:已 install 的机器上 Vivado_init.tcl 先 source 本脚本绑 9999,
    ## Python spawn 的 -source 临时脚本随后再次 source → start 二次执行。
    ## 不关旧 socket 就会一个进程同时监听两个端口:默认 9999 的 probe/attach
    ## 会串到这台本应独立的实例上(0.3.22 审计 docs P1 根因)。先关旧再绑新。
    ## 运行期 puts 保持纯 ASCII:Vivado 2019.1 按系统编码 source 本脚本,
    ## 中文输出在 cp936/cp1252 控制台会乱码(本文件注释不输出,不受影响)
    if {$server_sock ne ""} {
        # 端口没变且还在监听：回调按名字查找，已经是新定义，不用重新绑定
        if {$active_port == $port && ![catch {fconfigure $server_sock -sockname}]} {
            puts "vivado-mcp server already listening on port $port"
            return $port
        }
        puts "vivado-mcp: rebind: closing old port $active_port, rebinding to $port"
        catch {close $server_sock}
        set server_sock {}
        set active_port 0
    }

    # -myaddr 127.0.0.1:只绑回环。Tcl socket -server 默认绑 0.0.0.0(全部接口),
    # 该通道执行任意 Tcl 且无鉴权,绑全接口 = 把任意代码执行开放给局域网。
    # Python 客户端全程只连 127.0.0.1,绑回环零功能损失。
    if {[catch {socket -server ::vmcp::on_accept -myaddr 127.0.0.1 $port} sock] == 0} {
        set server_sock $sock
        set active_port $port
        puts "vivado-mcp server ready on port $port"
        return $port
    }
    # 端口被占用：静默退出（如再开一个 GUI），绝不滑到别人端口
    puts "vivado-mcp: port $port busy, exiting (not sliding to another port)"
    return 0
}

## 延迟启动回调:事件循环跑起来后再判模式。
## -source 路径已立即启动时直接跳过,不能走 rebind 把刚开好的分配端口关掉重开。
proc ::vmcp::deferred_start {} {
    variable server_sock
    if {$server_sock ne ""} {
        return
    }
    if {$::rdi::mode eq "gui"} {
        ::vmcp::start
    } else {
        puts "vivado-mcp: $::rdi::mode mode, server not started"
    }
}

## 启动:只在 GUI 模式起 server。
## 已 install 的机器上 tcl/batch 模式(mode="tcl" 会话、launch_runs 子进程)也会
## source 本脚本;不拦就会抢走 9999,mode="gui" 默认 probe 9999 时接管到这个
## 看不见的无界面会话。
## 但 Vivado_init.tcl 阶段即使是 GUI,::rdi::mode 也还是 "tcl",此时无法区分,
## 只能 after idle 推迟到事件循环里再判(tcl/batch 下回调不触发或触发时不是 gui)。
## -source 阶段 mode 已是 gui,立即启动(MCP 拉起 GUI 的分配端口走这条)。
## ::rdi::mode 不存在(裸 tclsh)时照旧立即启动。
## 确需在 tcl 模式 attach 的,可在该会话里手动调 ::vmcp::start。
if {![info exists ::rdi::mode] || $::rdi::mode eq "gui"} {
    ::vmcp::start
} else {
    puts "vivado-mcp: rdi::mode=$::rdi::mode at load, server start deferred (GUI only)"
    after idle ::vmcp::deferred_start
}

## Vivado GUI 主事件循环自动驱动 fileevent，无需 vwait

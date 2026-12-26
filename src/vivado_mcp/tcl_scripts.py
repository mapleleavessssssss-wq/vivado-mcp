"""诊断用 Tcl 脚本模板。

所有 Tcl 脚本要求：
- Tcl 8.5 兼容（Vivado 2019.1）
- 输出带 VMCP_ 前缀的结构化标记，便于 Python 解析
- 使用 string match 而非高级正则（性能 + 兼容性）
- Python 的 {run_name} / {impl_run} 占位符由 .format() 填充
  （注意：Tcl 花括号在 Python f-string 中需要双写 {{ }}）
"""

# --------------------------------------------------------------------------- #
#  轻量计数：统计 runme.log 中 error / critical_warning / warning 数量
#  用于 _launch_and_wait 后快速诊断（<2s）
# --------------------------------------------------------------------------- #

# --------------------------------------------------------------------------- #
#  通用:当前生效的约束集和 run。工程可以有多套,Vivado 只用激活的那套,
#  写死 constrs_1 / synth_1 / impl_1 会查到没在用的结果。取不到时退回默认名字。
# --------------------------------------------------------------------------- #

_ACTIVE_CONSTRS = """\
if {[catch {current_fileset -constrset} __constrs] || $__constrs eq ""} {
    set __constrs constrs_1
}
"""

_ACTIVE_RUNS = """\
if {[catch {current_run -quiet -synthesis} __synth_run] || $__synth_run eq ""} {
    set __synth_run synth_1
}
if {[catch {current_run -quiet -implementation} __impl_run] || $__impl_run eq ""} {
    set __impl_run impl_1
}
"""

# --------------------------------------------------------------------------- #
#  通用:列出项目当前生效的 XDC 文件路径(不含已禁用的文件)
#  诊断工具多处共用,抽出避免重复
# --------------------------------------------------------------------------- #

LIST_PROJECT_XDC_FILES = _ACTIVE_CONSTRS + """\
foreach __f [get_files -quiet -of_objects [get_filesets $__constrs] \
        -filter {FILE_TYPE == XDC && IS_ENABLED}] {
    puts "VMCP_XDC_FILE:$__f"
}
"""


COUNT_WARNINGS = """\
set __run_dir [get_property DIRECTORY [get_runs {run_name}]]
set __log "$__run_dir/runme.log"
if {{[file exists $__log]}} {{
    set __fp [open $__log r]
    set __err 0
    set __cw 0
    set __w 0
    while {{[gets $__fp __line] >= 0}} {{
        if {{[string match "CRITICAL WARNING:*" $__line]}} {{
            incr __cw
        }} elseif {{[string match "ERROR:*" $__line]}} {{
            incr __err
        }} elseif {{[string match "WARNING:*" $__line]}} {{
            incr __w
        }}
    }}
    close $__fp
    puts "VMCP_DIAG:errors=$__err,critical_warnings=$__cw,warnings=$__w"
    puts "VMCP_DIAG_LOG:[file mtime $__log]-[file size $__log]"
    catch {{ puts "VMCP_DIAG_STATUS:[get_property STATUS [get_runs {run_name}]]" }}
}} else {{
    puts "VMCP_DIAG:errors=-1,critical_warnings=-1,warnings=-1"
}}
"""

# --------------------------------------------------------------------------- #
#  轮询 run 状态(D5 架构:Python 侧轮询代替 wait_on_run,避免冻住 GUI event loop)
#  占位符 {run_name}。输出单行 VMCP_POLL|<STATUS>|<PROGRESS>|<STATS.ELAPSED>
#  flow_tools._poll_run_until_done 是唯一消费方(单一来源,勿在 .py 内重写)
# --------------------------------------------------------------------------- #

POLL_RUN_STATUS = """\
set __r [get_runs {run_name}]
set __s [get_property STATUS $__r]
set __p [get_property PROGRESS $__r]
set __e [get_property STATS.ELAPSED $__r]
puts "VMCP_POLL|$__s|$__p|$__e"
"""

# --------------------------------------------------------------------------- #
#  列出全部实现 run 的策略、状态和 STATS.* 数值,用于对比多个 run。不打开设计。
#  每个属性单独 catch:各版本的属性不完全一样,取不到就不输出,由 Python 显示为空。
#  格式:VMCP_IMPL_RUN:<run> 后面跟若干 VMCP_IMPL_PROP:<属性>=<值>,最后 VMCP_IMPL_DONE;
#  出错时输出 VMCP_IMPL_ERR:<原因>。
#  无 Python 占位符,直接用单花括号。
# --------------------------------------------------------------------------- #

QUERY_IMPL_RUNS = """\
if {[catch {current_project} __err]} {
    puts "VMCP_IMPL_ERR:没有打开的工程"
} elseif {[catch {get_runs -quiet -filter {IS_IMPLEMENTATION}} __runs]} {
    puts "VMCP_IMPL_ERR:读取 run 列表失败: $__runs"
} else {
    foreach __r $__runs {
        puts "VMCP_IMPL_RUN:$__r"
        foreach __p {STRATEGY STATUS PARENT CONSTRSET PART NEEDS_REFRESH STATS.ELAPSED
                STATS.WNS STATS.TNS STATS.WHS STATS.THS STATS.TPWS STATS.FAILED_NETS} {
            if {![catch {get_property $__p $__r} __v]} { puts "VMCP_IMPL_PROP:$__p=$__v" }
        }
        # 源文件改过但还没重新综合时,过期标记可能只在综合 run 上
        if {![catch {get_property NEEDS_REFRESH [get_runs [get_property PARENT $__r]]} __v]} {
            puts "VMCP_IMPL_PROP:PARENT_NEEDS_REFRESH=$__v"
        }
    }
    puts "VMCP_IMPL_DONE"
}
"""

# --------------------------------------------------------------------------- #
#  原子启动 run：同一条 Tcl 命令内检查运行态，再 reset + launch。
#  防止两个并发 MCP 工作流在 Python 多次 execute 之间交错，重置正在运行的同名 run。
#  输出：VMCP_RUN_LAUNCH|started/busy/missing|<STATUS>
# --------------------------------------------------------------------------- #

LAUNCH_RUN_IF_IDLE = """\
set __r [get_runs -quiet {run_name}]
if {{$__r eq ""}} {{
    puts "VMCP_RUN_LAUNCH|missing|"
}} else {{
    set __s [get_property STATUS $__r]
    if {{[string match -nocase "*Running*" $__s]
         || [string match -nocase "*Queued*" $__s]}} {{
        puts "VMCP_RUN_LAUNCH|busy|$__s"
    }} else {{
        reset_run {run_name}
        launch_runs {run_name} -jobs {jobs}
        puts "VMCP_RUN_LAUNCH|started|[get_property STATUS $__r]"
    }}
}}
"""

# --------------------------------------------------------------------------- #
#  查询 sources_1 fileset 上的参数覆盖(generic / verilog_define)
#  用途(PRD B4):_launch_and_wait 启动综合/实现前读取,把 fileset 上设置的参数
#  明示进结果。这些是 fileset 配置值，不代表综合后的参数验证结论。
#  无 Python 占位符,直接用单花括号。
# --------------------------------------------------------------------------- #

QUERY_FILESET_OVERRIDES = """\
set __fs [get_filesets sources_1]
puts "VMCP_FS_OVERRIDE:generic=[get_property generic $__fs]"
puts "VMCP_FS_OVERRIDE:verilog_define=[get_property verilog_define $__fs]"
"""

# --------------------------------------------------------------------------- #
#  查询当前项目的 target_simulator(XSim / ModelSim / Questa / VCS / IES ...)
#  用途:_diagnose_sim_run 在日志拍空、走 XSim 专属 bat fallback 之前 guard ——
#  第三方仿真器的日志不在 */xsim/ 下,拍空是预期,误导性结论比没结论更糟。
#  无 Python 占位符,直接用单花括号。
# --------------------------------------------------------------------------- #

QUERY_TARGET_SIMULATOR = """\
if {[catch {get_property target_simulator [current_project]} __ts]} {
    puts "VMCP_TARGET_SIM:error=$__ts"
} else {
    puts "VMCP_TARGET_SIM:$__ts"
}
"""

# --------------------------------------------------------------------------- #
#  查询当前打开的 project(PRD A2:启动横幅项目提示)
#  无项目时 current_project 直接报错 → catch 住置空。输出单行 VMCP_CURPROJ:<name>,
#  有项目时再输出 VMCP_CURPROJ_DIR:<工程目录>(取不到则省略)。
#  消费方:gui_session._query_current_project —— 走**一次性独立短连接**发送,
#  绝不在会话主连接上跑(主连接查询超时的残留响应会让后续 execute 永久错位)。
#  无 Python 占位符,直接用单花括号。
# --------------------------------------------------------------------------- #

QUERY_CURRENT_PROJECT = """\
if {[catch {current_project} __p]} { set __p "" }
puts "VMCP_CURPROJ:$__p"
if {$__p ne ""} { catch { puts "VMCP_CURPROJ_DIR:[get_property DIRECTORY [current_project]]" } }
"""

# 真实 vivado.exe 的 pid 和工作目录。spawn 拿到的是外层 cmd(vivado.bat),
# 只有 Tcl 里的 [pid] 才是 vivado.exe。走一次性短连接,不碰会话主连接。
# VMCP_PROC_SPAWN 回答"是哪次 spawn 启动的":环境变量在进程一启动就有,全局变量由
# -source 的临时脚本设置,任一对上即可。用户自己开的 Vivado 两个都没有,输出为空。
# 输出:VMCP_PROC_PID:<pid> / VMCP_PROC_CWD:<pwd> / VMCP_PROC_SPAWN:<标记,可为空>
# / VMCP_PROC_VERSION:<版本,如 2019.1;查不到时没有这一行>
QUERY_VIVADO_PROCESS = """\
puts "VMCP_PROC_PID:[pid]"
puts "VMCP_PROC_CWD:[pwd]"
set __spawn [list]
foreach __v {::env(VMCP_SPAWN_TOKEN) ::VMCP_SPAWN_TOKEN} {
    if {[info exists $__v]} { lappend __spawn [set $__v] }
}
puts "VMCP_PROC_SPAWN:[join $__spawn { }]"
catch { puts "VMCP_PROC_VERSION:[version -short]" }
"""

# 打开 Hardware Manager。2019.1 及更早没有 open_hw_manager,命令叫 open_hw。
# 不用 info commands 判断:Vivado 的命令可能用到时才加载。只有报"没有这个命令"才换,
# 其他错误照常抛出。
OPEN_HW_MANAGER = """\
if {[catch {open_hw_manager} __err]} {
    if {![string match "*invalid command name*open_hw_manager*" $__err]} { error $__err }
    open_hw
}
"""

# 连接 hw_server 并打开下载器。占位符 {url}、{target}(都已校验,可以裸拼),
# {local} 为 1 表示本机地址:这时连不上服务器,可以自己启动 hw_server。
# 用户可能已经在 Hardware Manager 里连好了:同一地址再 connect_hw_server 会报错(UG835),
# 所以已有的连接和已打开的下载器直接沿用,也从不断开。
# 服务器按 NAME 认(可能是"主机:端口",也可能只有主机名,这时再核对 SID 末尾的端口);
# PORT 属性不能用,UG912 的示例里它不是 hw_server 的端口。
# 连着多个服务器时只在指定的那个里找下载器,避免下载到别的板子。
# 连接失败、找不到或打不开下载器时,在原来的错误后面补上检查步骤;
# 下载器找到了、只是 target 写得不对时列出现有的,不补。
# 结果:__get_devs 是列出所选下载器上器件的命令,供 SELECT_HW_DEVICE 使用。
OPEN_HW_TARGET = """\
set __url {{{url}}}
set __pattern {{{target}}}
set __mismatch 0
set __server_failed 0
if {{[catch {{
    set __host $__url
    set __port ""
    regexp {{^(.*):([0-9]+)$}} $__url -> __host __port
    set __srv ""
    foreach __s [get_hw_servers -quiet] {{
        set __name [get_property NAME $__s]
        set __sid ""
        catch {{ set __sid [get_property SID $__s] }}
        if {{[string equal -nocase $__name $__url] || ([string equal -nocase $__name $__host]
                && [string match "*:$__port" $__sid])}} {{
            set __srv $__s
            break
        }}
    }}
    if {{$__srv eq ""}} {{
        set __server_failed 1
        connect_hw_server -url $__url
        set __server_failed 0
    }} else {{
        puts "沿用已有的 hw_server 连接: $__name"
        current_hw_server $__srv
    }}
    set __all [get_hw_targets]
    set __found [get_hw_targets -quiet $__pattern]
    if {{[llength [get_hw_servers -quiet]] > 1}} {{
        set __all [get_hw_targets -quiet -of_objects [current_hw_server]]
        set __keep [list]
        foreach __t $__found {{
            if {{[lsearch -exact $__all $__t] >= 0}} {{ lappend __keep $__t }}
        }}
        set __found $__keep
    }}
    if {{[llength $__found] == 0}} {{
        if {{[llength $__all] > 0}} {{
            set __mismatch 1
            error "没有名字匹配 $__pattern 的下载器。现有的下载器: $__all"
        }}
        error "hw_server $__url 上没有下载器"
    }}
    set __tgt ""
    set __others 0
    foreach __t [get_hw_targets -quiet] {{
        set __open 0
        catch {{ set __open [get_property IS_OPENED $__t] }}
        if {{![string is true -strict $__open]}} {{ continue }}
        if {{$__tgt eq "" && [lsearch -exact $__found $__t] >= 0}} {{
            set __tgt $__t
        }} else {{
            incr __others
        }}
    }}
    if {{$__tgt eq ""}} {{
        set __tgt [lindex $__found 0]
        open_hw_target $__tgt
    }} else {{
        puts "沿用已打开的下载器: $__tgt"
        current_hw_target $__tgt
    }}
    if {{[llength $__found] > 1}} {{
        puts "找到 [llength $__found] 个下载器,使用 $__tgt。用 target 参数可以指定其他的: $__found"
    }}
}} __err]}} {{
    if {{!$__mismatch}} {{
        append __err "\n没有找到开发板。请检查：1. 板子已上电，USB 已插好；2. 下载线驱动已安装；"
        append __err "3. 没有别的 Vivado 或 Hardware Manager 占着下载器。"
        if {{$__server_failed && {local}}} {{
            append __err "\n也可以手动运行 Vivado 自带的 hw_server，然后重试。"
        }}
    }}
    error $__err
}}
# 还开着别的下载器时,get_hw_devices 可能把那边的器件也列出来
set __get_devs {{get_hw_devices}}
if {{$__others > 0}} {{ set __get_devs {{get_hw_devices -of_objects [current_hw_target]}} }}
"""

# 这次没有 .ltx 时,清掉器件上一次留下的探针文件设置,否则会拿旧探针去对新比特流。
# 没有设置过就什么都不改;清不掉只提示,不影响下载。
CLEAR_HW_PROBES = """\
foreach __p {PROBES.FILE FULL_PROBES.FILE} {
    if {[catch {get_property $__p $dev} __old] || $__old eq ""} { continue }
    if {[catch {set_property $__p {} $dev} __err]} {
        puts "\\[WARN\\] 器件上还留着旧的探针文件设置($__p: $__old),没有清掉: $__err"
    } else {
        puts "已清除旧的探针文件设置($__p: $__old)"
    }
}
"""

# 下载后核对调试核,接在 program_hw_devices 之后。占位符 {want}:.ltx 里的 ILA 个数。
# 比特流这时已经下载成功,所以这里的任何失败都只提示,不能让整次调用变成失败。
CHECK_HW_ILAS = """\
if {{[catch {{
    refresh_hw_device $dev
    set __ilas [get_hw_ilas -quiet -of_objects $dev]
    puts "检测到 [llength $__ilas] 个 ILA,探针文件里有 {want} 个"
    foreach __i $__ilas {{
        set __line "  $__i"
        # 实例名在新版本里是 CELL_NAME,旧版本里是 INSTANCE_NAME
        if {{![catch {{get_property CELL_NAME $__i}} __v]
                || ![catch {{get_property INSTANCE_NAME $__i}} __v]}} {{
            append __line "  实例: $__v"
        }}
        foreach {{__p __label}} {{CONTROL.DATA_DEPTH 深度 STATUS.CORE_STATUS 状态}} {{
            if {{![catch {{get_property $__p $__i}} __v]}} {{ append __line "  $__label: $__v" }}
        }}
        puts $__line
    }}
    if {{[llength $__ilas] > 0}} {{ puts "抓波形用 query_waveform 的 capture 参数" }}
    if {{[llength $__ilas] < {want}}} {{
        puts "\\[WARN\\] 比特流已下载,但检测到的 ILA 比探针文件里少。常见原因:"
        puts "  1. dbg_hub 的时钟没有跑起来(例如 MMCM 没有锁定,或 Zynq 的 PS 还没有启动)"
        puts "  2. .ltx 和 .bit 不是同一次实现生成的"
    }}
}} __err]}} {{
    puts "\\[WARN\\] 比特流已下载,但读取 ILA 失败: $__err"
}}
"""

# 列出当前器件上的 ILA 和探针。无占位符。
# 位宽从触发比较值取(形如 eq8'hXX),它就是设触发时要写的宽度;只能采集、不能触发的探针
# 没有这个值,位宽改从 PROBE_PORT_BIT_COUNT 取。名字放在最后,里面可以有任何字符。
# 输出:VMCP_ILA_DEV:<器件> / VMCP_ILA:<深度>|<状态>|<名字> / VMCP_ILA_CELL:<实例名>
# / VMCP_PROBE:<可触发的位宽,可空>|<端口位宽,可空>|<名字>,探针跟在所属 ILA 后面
QUERY_HW_ILAS = """\
set __dev ""
catch { set __dev [current_hw_device] }
puts "VMCP_ILA_DEV:$__dev"
foreach __i [get_hw_ilas -quiet] {
    set __depth ""
    set __status ""
    catch { set __depth [get_property CONTROL.DATA_DEPTH $__i] }
    catch { set __status [get_property STATUS.CORE_STATUS $__i] }
    puts "VMCP_ILA:$__depth|$__status|$__i"
    # 实例名在新版本里是 CELL_NAME,旧版本里是 INSTANCE_NAME
    if {![catch {get_property CELL_NAME $__i} __v]
            || ![catch {get_property INSTANCE_NAME $__i} __v]} { puts "VMCP_ILA_CELL:$__v" }
    foreach __p [get_hw_probes -quiet -of_objects $__i] {
        set __w ""
        set __bits ""
        catch { regexp {^[a-zA-Z]+(\\d+)'} [get_property TRIGGER_COMPARE_VALUE $__p] -> __w }
        catch { set __bits [get_property PROBE_PORT_BIT_COUNT $__p] }
        puts "VMCP_PROBE:$__w|$__bits|$__p"
    }
}
"""

# 按名字取一个 ILA,结果放进 __ila。占位符 {ila}(已转义的 Tcl 字符串)。
# 不把名字当通配符用:实例名里常有方括号。
_FIND_HW_ILA = """\
set __ila ""
foreach __i [get_hw_ilas -quiet] {{
    if {{"$__i" eq {ila}}} {{ set __ila $__i; break }}
}}
if {{$__ila eq ""}} {{ error "没有找到这个 ILA,可能已经重新下载或断开了" }}
"""

# 设好触发条件并启动采集。占位符:{ila};{depth} 采样深度,空串表示用最大值;
# {position} 触发点在缓冲区里的位置,空串表示正中间;{match} AND 或 OR;
# {probes} 是"探针名 比较值"交替的 Tcl 列表内容;{now} 为 -trigger_now 或空。
# 先 reset_hw_ila,清掉上一次留在探针上的条件。
ARM_HW_ILA = _FIND_HW_ILA + """\
reset_hw_ila $__ila
if {{"{depth}" ne ""}} {{ set_property CONTROL.DATA_DEPTH {{{depth}}} $__ila }}
set __depth [get_property CONTROL.DATA_DEPTH $__ila]
set __pos {{{position}}}
if {{$__pos eq ""}} {{ set __pos [expr {{$__depth / 2}}] }}
if {{$__pos >= $__depth}} {{ error "position 必须小于采样深度 $__depth" }}
set_property CONTROL.TRIGGER_POSITION $__pos $__ila
set_property CONTROL.TRIGGER_CONDITION {match} $__ila
foreach {{__name __value}} [list {probes}] {{
    set __probe ""
    foreach __p [get_hw_probes -quiet -of_objects $__ila] {{
        if {{"$__p" eq $__name}} {{ set __probe $__p; break }}
    }}
    if {{$__probe eq ""}} {{ error "没有找到探针 $__name" }}
    set_property TRIGGER_COMPARE_VALUE $__value $__probe
}}
run_hw_ila {now} $__ila
"""

# 等一小段时间,看采集完成没有。占位符 {ila}、{minutes}(wait_on_hw_ila 的单位是分钟)。
# 到时间没有采满时,不同版本可能报错,也可能正常返回,所以还要看状态。
# 输出:VMCP_ILA_WAIT:<是否报错>|<经过的毫秒>|<状态>|<报错内容>
WAIT_HW_ILA = _FIND_HW_ILA + """\
set __t0 [clock milliseconds]
set __rc [catch {{ wait_on_hw_ila -timeout {minutes} $__ila }} __err]
set __ms [expr {{[clock milliseconds] - $__t0}}]
set __status ""
catch {{ set __status [get_property STATUS.CORE_STATUS $__ila] }}
if {{!$__rc}} {{ set __err "" }}
puts "VMCP_ILA_WAIT:$__rc|$__ms|$__status|[string map [list \\n " "] $__err]"
"""

# 读回采集的数据,存成 VCD。占位符 {ila}、{path}。path 是临时文件名,不会和已有的文件重名。
# 输出:VMCP_ILA_SAVED:<深度>|<触发位置>
SAVE_HW_ILA = _FIND_HW_ILA + """\
write_hw_ila_data -vcd_file {path} [upload_hw_ila_data $__ila]
puts "VMCP_ILA_SAVED:[get_property CONTROL.DATA_DEPTH $__ila]|\
[get_property CONTROL.TRIGGER_POSITION $__ila]"
"""

# 从 JTAG 链上选要编程的 FPGA,结果放进 dev。调用前先设 __bit_part(比特流的器件型号,可为空)
# 和 __get_devs(列出器件的命令,OPEN_HW_TARGET 会设好)。
# Zynq 链上还有 arm_dap,常排在第一个,不能编程。链上有多个 FPGA 时选型号与比特流一致的;
# 都对不上就用第一个,由 Vivado 核对 IDCODE。
# 器件名形如 xc7z020_1、xczu9_0,去掉序号后是比特流型号的开头;后面紧跟数字的不算,
# 否则 xczu1 会匹配 xczu19eg。最后按位置重新取一次,保证 dev 是 hw_device 对象。
SELECT_HW_DEVICE = """\
set __fpgas [list]
set __names [list]
foreach __d [eval $__get_devs] {
    lappend __names "$__d"
    if {![string match -nocase "arm_dap*" $__d]} { lappend __fpgas "$__d" }
}
if {[llength $__fpgas] == 0} {
    error "JTAG 链上没有可编程的 FPGA。检测到的器件: $__names"
}
set __name [lindex $__fpgas 0]
foreach __d $__fpgas {
    regsub {_\\d+$} $__d {} __model
    set __n [string length $__model]
    if {[string equal -nocase -length $__n $__model $__bit_part]
            && ![string is digit -strict [string index $__bit_part $__n]]} {
        set __name $__d
        break
    }
}
set dev [lindex [eval $__get_devs] [lsearch -exact $__names $__name]]
"""

# --------------------------------------------------------------------------- #
#  提取 CRITICAL WARNING 详情：逐行扫描 runme.log，只输出 CW 行
#  格式：VMCP_CW:行号|原始文本
# --------------------------------------------------------------------------- #

EXTRACT_CRITICAL_WARNINGS = """\
set __run_dir [get_property DIRECTORY [get_runs {run_name}]]
set __log "$__run_dir/runme.log"
if {{[file exists $__log]}} {{
    set __fp [open $__log r]
    set __ln 0
    while {{[gets $__fp __line] >= 0}} {{
        incr __ln
        if {{[string match "CRITICAL WARNING:*" $__line]}} {{
            puts "VMCP_CW:$__ln|$__line"
        }}
    }}
    close $__fp
    puts "VMCP_CW_DONE"
}} else {{
    puts "VMCP_CW_ERROR:runme.log not found at $__log"
}}
"""

# --------------------------------------------------------------------------- #
#  提取 ERROR 详情：逐行扫描 runme.log，只输出 ERROR: 前缀行
#  格式：VMCP_RUNLOG_ERR:行号|原始文本
#  用途：补齐 get_critical_warnings 的严重级别盲区（ERROR > CW）
#
#  注意:前缀用 ``VMCP_RUNLOG_ERR:`` 而非 ``VMCP_ERR:``,避免和内部 sentinel
#  协议的 ``VMCP_ERR: $__out``(见 tcl_utils.py wrap_command)命名冲突 ——
#  SubprocessSession 会对 ``VMCP_ERR:`` 开头的行做前缀剥离,我们应用层输出
#  的 ERROR 详情会被吞掉。0.3.10 field test 发现。
# --------------------------------------------------------------------------- #

EXTRACT_ERRORS = """\
set __run_dir [get_property DIRECTORY [get_runs {run_name}]]
set __log "$__run_dir/runme.log"
if {{[file exists $__log]}} {{
    set __fp [open $__log r]
    set __ln 0
    while {{[gets $__fp __line] >= 0}} {{
        incr __ln
        if {{[string match "ERROR:*" $__line]}} {{
            puts "VMCP_RUNLOG_ERR:$__ln|$__line"
        }}
    }}
    close $__fp
    puts "VMCP_RUNLOG_ERR_DONE"
}} else {{
    puts "VMCP_RUNLOG_ERR_MISSING:runme.log not found at $__log"
}}
"""

# --------------------------------------------------------------------------- #
#  Bitstream 前置检查：查询实现状态 + CRITICAL WARNING 计数 + 前 10 条样本
# --------------------------------------------------------------------------- #

# --------------------------------------------------------------------------- #
#  查询 IP 实例的所有 CONFIG.* 参数
#  格式：VMCP_IP_INFO:vlnv / VMCP_IP_PARAM:name|value / VMCP_IP_PARAM_DONE
# --------------------------------------------------------------------------- #

INSPECT_IP_PARAMS = """\
set __ip [get_ips {ip_name}]
if {{$__ip eq ""}} {{
    puts "VMCP_IP_PARAM_ERROR:IP '{ip_name}' not found"
}} else {{
    set __props [list_property $__ip]
    if {{[lsearch -exact $__props VLNV] >= 0}} {{
        set __vlnv [get_property VLNV $__ip]
    }} elseif {{[lsearch -exact $__props IPDEF] >= 0}} {{
        set __vlnv [get_property IPDEF $__ip]
    }} else {{
        set __vlnv "<unknown>"
    }}
    puts "VMCP_IP_INFO:$__vlnv"
    foreach __p $__props {{
        if {{[string match "CONFIG.*" $__p]}} {{
            set __val [get_property $__p $__ip]
            puts "VMCP_IP_PARAM:$__p|$__val"
        }}
    }}
    puts "VMCP_IP_PARAM_DONE"
}}
"""

# --------------------------------------------------------------------------- #
#  查询当前设计的阶段来源(post-synth / post-place / post-route)
#  用途:get_timing_report 报告头部元信息,区分估算时序 vs 最终时序
#  格式:VMCP_STAGE:stage=<stage>|synth_status=<s>|impl_status=<i>
# --------------------------------------------------------------------------- #

# 注意: 下面两个脚本没有 Python 占位符,直接用单花括号 `{` `}`(不走 .format())。
# 其他脚本(如 EXTRACT_ERRORS)因为要通过 .format(run_name=...) 传参,所以必须用双花括号转义。
# $__fresh_run 或它依赖的综合 run 过期时输出 VMCP_RUN_STALE:<run>。
# 属性取不到时什么都不输出,不能当成过期
_REPORT_STALE = """\
set __stale 0
set __parent ""
catch { set __parent [get_property PARENT [get_runs -quiet $__fresh_run]] }
foreach __r [list $__fresh_run $__parent] {
    if {$__r ne "" && ![catch {get_property NEEDS_REFRESH [get_runs $__r]} __v]
        && [string is true -strict $__v]} {
        set __stale 1
    }
}
if {$__stale} { puts "VMCP_RUN_STALE:$__fresh_run" }
"""


def query_run_stale(run_name: str) -> str:
    """源文件或约束在 run_name 跑完之后改过时,输出 VMCP_RUN_STALE:<run>。"""
    return f"set __fresh_run {run_name}\n" + _REPORT_STALE


# 读 $__check_run 目录里布线后自动生成的 DRC 和 methodology 报告,只读到汇总表为止。
# 默认报告名是 <顶层>_drc_routed.rpt 和 <顶层>_methodology_drc_routed.rpt,后者也符合前者的
# 通配,要排除。有多份时先用当前顶层的,没有再取最新的。Vivado 先写 <顶层>_routed.dcp 再生成报告,
# 所以报告比它早就是旧的。
# 输出:VMCP_CHECK_DIR:<目录>|<顶层>
#       VMCP_CHECK_RPT:<DRC|Methodology>|<file|old|line|error>|<内容>
_REPORT_CHECKS = """\
catch {
    set __check_dir [get_property DIRECTORY [get_runs $__check_run]]
    set __check_top ""
    catch {
        set __check_top [get_property TOP [get_filesets [get_property SRCSET \\
            [get_runs $__check_run]]]]
    }
    puts "VMCP_CHECK_DIR:$__check_dir|$__check_top"
    set __routed_at 0
    foreach __f [glob -nocomplain -directory $__check_dir *_routed.dcp] {
        if {[file mtime $__f] > $__routed_at} { set __routed_at [file mtime $__f] }
    }
    foreach {__kind __suffix} {DRC _drc_routed.rpt Methodology _methodology_drc_routed.rpt} {
        set __newest ""
        foreach __f [glob -nocomplain -directory $__check_dir *$__suffix] {
            if {$__kind eq "DRC" && [string match *_methodology_drc_routed.rpt $__f]} { continue }
            if {$__newest eq "" || [file mtime $__f] > [file mtime $__newest]} { set __newest $__f }
        }
        # 目录里还有别的模块的报告时,用当前顶层的那份
        set __own [file join $__check_dir $__check_top$__suffix]
        if {$__check_top ne "" && [file exists $__own]} { set __newest $__own }
        if {$__newest eq ""} { continue }
        puts "VMCP_CHECK_RPT:$__kind|file|$__newest"
        puts "VMCP_CHECK_RPT:$__kind|old|[expr {[file mtime $__newest] < $__routed_at}]"
        if {[catch {
            set __fp [open $__newest r]
            set __in_summary 0
            while {[gets $__fp __line] >= 0} {
                set __line [string trim $__line]
                if {[string match "Violations found:*" $__line]} { set __in_summary 1 }
                if {!$__in_summary} { continue }
                if {[string match "2. REPORT DETAILS*" $__line]} { break }
                puts "VMCP_CHECK_RPT:$__kind|line|$__line"
            }
        } __err]} { puts "VMCP_CHECK_RPT:$__kind|error|$__err" }
        catch { close $__fp }
    }
}
"""


def query_check_reports(run_name: str) -> str:
    """读取 run_name 目录里布线后的 DRC 和 methodology 报告。"""
    return f"set __check_run {run_name}\n" + _REPORT_CHECKS


# 打开着设计时重新运行同一个 run,Vivado 不会重新加载,NEEDS_REFRESH 也是 0(2019.1 实测)。
# 所以输出这个 run 自动生成的报告,由 Python 和打开的设计比较:
#   VMCP_OPEN_REDO:<run>       正在重新运行或已经重置,打开的一定是旧设计
#   VMCP_OPEN_TIMING:<一行>    布线后时序报告的摘要表
#   VMCP_OPEN_NO_TIMING:<run>  已经布线,但没有这份报告,或者报告比设计还早
#   VMCP_OPEN_CELLS:<一行>     布局后资源报告的 Primitives 表。之后做过 phys_opt 时单元数会变,不比较
_REPORT_OPEN_RUN = """\
catch {
    set __open_dir [get_property DIRECTORY [get_runs $__open_run]]
    set __open_status [string tolower [get_property STATUS [get_runs $__open_run]]]
    set __open_dcp [list *_routed.dcp *_postroute_physopt.dcp]
    if {[get_property IS_SYNTHESIS [get_runs $__open_run]]} { set __open_dcp [list *.dcp] }
    set __open_dcps [glob -nocomplain -directory $__open_dir {*}$__open_dcp]
    if {[regexp {running|queued|not started} $__open_status] && [llength $__open_dcps] == 0} {
        puts "VMCP_OPEN_REDO:$__open_run"
    }
    set __made_at 0
    foreach __f $__open_dcps {
        if {[file mtime $__f] > $__made_at} { set __made_at [file mtime $__f] }
    }
    set __rpts ""
    foreach __f [glob -nocomplain -directory $__open_dir *_timing_summary_routed.rpt \
            *_timing_summary_postroute_physopted.rpt] {
        if {[file mtime $__f] >= $__made_at} {
            set __made_at [file mtime $__f]
            set __rpts [list TIMING $__f {Design Timing Summary$} {^\\s*-?[0-9.]+\\s}]
        }
    }
    if {$__rpts eq "" && ![get_property IS_SYNTHESIS [get_runs $__open_run]]
            && ([llength $__open_dcps] > 0 || [regexp \
                {^(route_design|phys_opt_design \\(post-route\\)|write_bitstream) complete} \
                $__open_status])} {
        puts "VMCP_OPEN_NO_TIMING:$__open_run"
    }
    if {[llength [glob -nocomplain -directory $__open_dir *physopt*.dcp]] == 0} {
        foreach __f [glob -nocomplain -directory $__open_dir *_utilization_placed.rpt] {
            lappend __rpts CELLS $__f {^[0-9]+\\. Primitives$} {^[0-9]+\\. (?!Primitives$)}
        }
    }
    foreach {__kind __f __from __to} $__rpts {
        set __fp [open $__f r]
        set __on 0
        while {[gets $__fp __line] >= 0} {
            if {[regexp $__from $__line]} { set __on 1 }
            if {$__on} { puts "VMCP_OPEN_$__kind:$__line"; incr __on }
            # 摘要的数字在标题后第 6 行。没有时钟约束时没有数字,不能把整份报告都读出来
            if {$__on && ([regexp $__to $__line] || ($__kind eq "TIMING" && $__on > 10))} {
                set __on 0
                if {$__kind eq "TIMING"} { break }
            }
        }
        close $__fp
    }
}
"""

# 当前打开的设计正好是某个 run 时输出 VMCP_OPEN_RUN:<run>;自己取名的设计、DCP 不输出
QUERY_OPEN_RUN = """\
set __open_run ""
if {![catch {current_design -quiet} __d] && $__d ne ""
    && ![catch {get_runs -quiet $__d} __found] && $__found eq $__d} {
    set __open_run $__d
    puts "VMCP_OPEN_RUN:$__open_run"
""" + _REPORT_OPEN_RUN + """\
}
"""

# 时序来自当前打开的设计。它是另一个 run 时,要报告那个 run 的状态
QUERY_DESIGN_STAGE = _ACTIVE_RUNS + QUERY_OPEN_RUN + """\
if {$__open_run ne ""} {
    if {![catch {get_property IS_SYNTHESIS [get_runs $__open_run]} __is_synth]
        && [string is boolean -strict $__is_synth]} {
        if {$__is_synth} { set __synth_run $__open_run } else { set __impl_run $__open_run }
    }
    set __fresh_run $__open_run
""" + _REPORT_STALE + """\
}
set __synth_status ""
set __impl_status ""
set __stage "unknown"
if {[llength [get_runs -quiet $__synth_run]] > 0} {
    set __synth_status [get_property STATUS [get_runs $__synth_run]]
}
if {[llength [get_runs -quiet $__impl_run]] > 0} {
    set __impl_status [get_property STATUS [get_runs $__impl_run]]
}
# run 状态不能证明 current_design 的阶段（可能仍打开 synth 或另一个 DCP）。
# 当前阶段由 Python 读取 report_timing_summary 的 Design State 报告头；这里
# 仅提供 run 状态背景。没有报告头时必须保持 unknown。
puts "VMCP_STAGE:stage=$__stage|synth_status=$__synth_status|impl_status=$__impl_status"
puts "VMCP_STAGE_RUNS:$__synth_run|$__impl_run"
if {[catch {report_route_status -return_string} __route_report]} {
    puts "VMCP_TIMING_ROUTE_ERROR:$__route_report"
} else {
    foreach __route_line [split $__route_report "\n"] {
        puts "VMCP_TIMING_ROUTE:$__route_line"
    }
}
"""

# --------------------------------------------------------------------------- #
#  一次性查询项目综合信息
#  输出多行 VMCP_PROJ:key=value,Python 侧解析
# --------------------------------------------------------------------------- #

QUERY_PROJECT_INFO = """\
# 项目基本信息
if {[catch {current_project} __proj]} {
    puts "VMCP_PROJ:error=no_project_open"
} else {
    set __name [get_property NAME [current_project]]
    set __dir  [get_property DIRECTORY [current_project]]
    set __part [get_property PART [current_project]]
    puts "VMCP_PROJ:project_name=$__name"
    puts "VMCP_PROJ:project_dir=$__dir"
    puts "VMCP_PROJ:part=$__part"

    # 顶层
    set __top [get_property TOP [current_fileset]]
    puts "VMCP_PROJ:top=$__top"

    # 源文件列表(sources_1)
    set __srcs [get_files -quiet -of_objects [get_filesets sources_1]]
    puts "VMCP_PROJ:source_count=[llength $__srcs]"
    foreach __f $__srcs {
        set __ft [get_property FILE_TYPE $__f]
        puts "VMCP_PROJ_FILE:source|$__ft|$__f"
    }

    # 当前生效的 XDC 约束文件
""" + _ACTIVE_CONSTRS + """\
    set __xdcs [get_files -quiet -of_objects [get_filesets $__constrs] \
                -filter {FILE_TYPE == XDC && IS_ENABLED}]
    puts "VMCP_PROJ:constrs_set=$__constrs"
    puts "VMCP_PROJ:xdc_count=[llength $__xdcs]"
    foreach __f $__xdcs {
        puts "VMCP_PROJ_FILE:xdc|XDC|$__f"
    }

    # simulation fileset 文件(testbench)。注意:sim_1 的 get_files 会带出
    # 继承自 sources_1 的设计源,这里只算 sim_1 独有的文件(真 testbench)
    if {[llength [get_filesets -quiet sim_1]] > 0} {
        set __sim_only [list]
        foreach __f [get_files -quiet -of_objects [get_filesets sim_1]] {
            if {[lsearch -exact $__srcs $__f] == -1} {
                lappend __sim_only $__f
            }
        }
        puts "VMCP_PROJ:sim_count=[llength $__sim_only]"
        foreach __f $__sim_only {
            set __ft [get_property FILE_TYPE $__f]
            puts "VMCP_PROJ_FILE:sim|$__ft|$__f"
        }
    } else {
        puts "VMCP_PROJ:sim_count=0"
    }

    # IP 列表
    set __ips [get_ips -quiet]
    puts "VMCP_PROJ:ip_count=[llength $__ips]"
    foreach __ip $__ips {
        set __ip_props [list_property $__ip]
        if {[lsearch -exact $__ip_props VLNV] >= 0} {
            set __vlnv [get_property VLNV $__ip]
        } elseif {[lsearch -exact $__ip_props IPDEF] >= 0} {
            set __vlnv [get_property IPDEF $__ip]
        } else {
            set __vlnv "<unknown>"
        }
        puts "VMCP_PROJ_IP:$__ip|$__vlnv"
    }

    # Run 状态
""" + _ACTIVE_RUNS + """\
    puts "VMCP_PROJ:synth_run=$__synth_run"
    puts "VMCP_PROJ:impl_run=$__impl_run"
    if {[llength [get_runs -quiet $__synth_run]] > 0} {
        puts "VMCP_PROJ:synth_status=[get_property STATUS [get_runs $__synth_run]]"
    } else {
        puts "VMCP_PROJ:synth_status=No run"
    }
    if {[llength [get_runs -quiet $__impl_run]] > 0} {
        puts "VMCP_PROJ:impl_status=[get_property STATUS [get_runs $__impl_run]]"
    } else {
        puts "VMCP_PROJ:impl_status=No run"
    }
    # 源文件或约束改过之后,Vivado 把旧结果标为 NEEDS_REFRESH(界面上显示 Out-of-date)
    foreach {__run __key} [list $__synth_run synth_outdated $__impl_run impl_outdated] {
        if {[llength [get_runs -quiet $__run]] > 0
            && ![catch {get_property NEEDS_REFRESH [get_runs $__run]} __stale]} {
            puts "VMCP_PROJ:$__key=$__stale"
        }
    }
    puts "VMCP_PROJ_DONE"
}
"""


# --------------------------------------------------------------------------- #
#  查询指定 run 的运行进度:状态 / PROGRESS / log 大小 / Phase 行 / 尾部 N 行
#  用于 get_run_progress 工具:长任务等待时看"走到哪一步"
#  格式:
#    VMCP_RUN:key=value            —— 元信息(status/progress/dir/log_*/total_lines)
#    VMCP_RUN_PHASE:lineno|text    —— Phase/Starting/Finished 关键阶段行
#    VMCP_RUN_TAIL:lineno|text     —— 日志尾部若干行
#    VMCP_RUN_DONE                 —— 结束标记
# --------------------------------------------------------------------------- #

QUERY_RUN_PROGRESS = """\
set __run [get_runs -quiet {run_name}]
if {{$__run eq ""}} {{
    puts "VMCP_RUN_ERROR:run '{run_name}' not found"
}} else {{
    set __status [get_property STATUS $__run]
    set __progress [get_property PROGRESS $__run]
    set __dir [get_property DIRECTORY $__run]
    set __log "$__dir/runme.log"
    puts "VMCP_RUN:status=$__status"
    puts "VMCP_RUN:progress=$__progress"
    puts "VMCP_RUN:dir=$__dir"
    if {{[file exists $__log]}} {{
        set __size [file size $__log]
        set __mtime [file mtime $__log]
        puts "VMCP_RUN:log_exists=1"
        puts "VMCP_RUN:log_size=$__size"
        puts "VMCP_RUN:log_mtime=$__mtime"
        set __fp [open $__log r]
        set __lines [list]
        while {{[gets $__fp __line] >= 0}} {{
            lappend __lines $__line
        }}
        close $__fp
        set __total [llength $__lines]
        puts "VMCP_RUN:total_lines=$__total"
        # 扫描 Phase / Starting / Finished / Running 关键阶段行
        set __ln 0
        foreach __line $__lines {{
            incr __ln
            if {{[regexp {{^Phase [0-9]+}} $__line]
              || [regexp {{^Starting }} $__line]
              || [regexp {{^Finished }} $__line]
              || [regexp {{^Running }} $__line]}} {{
                puts "VMCP_RUN_PHASE:$__ln|$__line"
            }}
        }}
        # tail 最后 {tail_n} 行
        set __start [expr {{$__total - {tail_n}}}]
        if {{$__start < 0}} {{ set __start 0 }}
        set __ln $__start
        foreach __line [lrange $__lines $__start end] {{
            incr __ln
            puts "VMCP_RUN_TAIL:$__ln|$__line"
        }}
    }} else {{
        puts "VMCP_RUN:log_exists=0"
    }}
    puts "VMCP_RUN_DONE"
}}
"""


# --------------------------------------------------------------------------- #
#  查询违例路径详情 (setup top 10 + hold top 5)
#  用途: 在 report_timing_summary 显示时序 FAIL 时,追加给出哪些路径违例、可以怎么修
#
#  实现细节:
#  - 不再自己尝试判 WNS/WHS — 调用方(Python 侧 get_timing_report)发现 timing_met
#    为 False 时才跑本脚本,避免浪费 10-30s 在健康工程上
#  - 输出用 VMCP_PATH_START / VMCP_PATH_END 分隔每段 report_timing 结果,
#    Python 侧按块解析
#  - report_timing 的 -return_string 会输出一大段原始文本(和 Slack 块格式相同),
#    所以这里把类型标签在块外面打,正文透传
# --------------------------------------------------------------------------- #

REPORT_VIOLATING_PATHS = """\
# Setup top 10
puts "VMCP_PATH_START:type=setup"
if {[catch {report_timing -delay_type max -max_paths 10 -return_string} __setup_out]} {
    puts "VMCP_PATH_ERROR:setup|$__setup_out"
} else {
    puts $__setup_out
}
puts "VMCP_PATH_END:type=setup"

# Hold top 5
puts "VMCP_PATH_START:type=hold"
if {[catch {report_timing -delay_type min -max_paths 5 -return_string} __hold_out]} {
    puts "VMCP_PATH_ERROR:hold|$__hold_out"
} else {
    puts $__hold_out
}
puts "VMCP_PATH_END:type=hold"

puts "VMCP_PATH_DONE"
"""


# --------------------------------------------------------------------------- #
#  Tail runme.log 末尾 N 行 + run STATUS
#  用途:get_critical_warnings 在 errors=0 且 cw=0 但实际失败时,扫描非标错误
#  (如 TclStackFree / xvlog not in PATH 等不带 ERROR: 前缀的内部异常)
#  格式:
#    VMCP_TAIL:status=<STATUS>     —— run 的 Vivado STATUS
#    VMCP_TAIL:total=<N>           —— 日志总行数
#    VMCP_TAIL:log_missing=1       —— runme.log 不存在时
#    VMCP_TAIL:error=run_not_found —— run 不存在时
#    VMCP_TAIL_LINE:<原行号>|<文本> —— tail 出的每行
#    VMCP_TAIL_DONE                 —— 结束标记
# --------------------------------------------------------------------------- #

TAIL_RUNME_LOG = """\
set __run [get_runs -quiet {run_name}]
if {{$__run eq ""}} {{
    puts "VMCP_TAIL:error=run_not_found"
}} else {{
    set __status [get_property STATUS $__run]
    set __run_dir [get_property DIRECTORY $__run]
    set __log "$__run_dir/runme.log"
    puts "VMCP_TAIL:status=$__status"
    if {{[file exists $__log]}} {{
        set __fp [open $__log r]
        set __lines [list]
        while {{[gets $__fp __l] >= 0}} {{
            lappend __lines $__l
        }}
        close $__fp
        set __total [llength $__lines]
        puts "VMCP_TAIL:total=$__total"
        set __start [expr {{$__total - {tail_n}}}]
        if {{$__start < 0}} {{ set __start 0 }}
        set __ln $__start
        foreach __l [lrange $__lines $__start end] {{
            incr __ln
            puts "VMCP_TAIL_LINE:$__ln|$__l"
        }}
    }} else {{
        puts "VMCP_TAIL:log_missing=1"
    }}
}}
puts "VMCP_TAIL_DONE"
"""


# 判断一个名字是不是仿真集:仿真集可以改名,不一定以 sim_ 开头。占位符 {name}。
QUERY_IS_SIM_FILESET = """\
set __fs [get_filesets -quiet {name}]
if {{$__fs ne "" && [get_property FILESET_TYPE $__fs] eq "SimulationSrcs"}} {{
    puts "VMCP_SIM_FILESET:1"
}}
"""


# --------------------------------------------------------------------------- #
#  Tail simulation fileset (仿真集) 下所有 xsim 子日志
#  Vivado launch_simulation 走 .bat/.sh 子进程调 xvlog/xelab/xsim,真错误在
#  <proj>.sim/<sim_fs>/<phase>/xsim/*.log,不进 runme.log。<phase> 是 behav,
#  或 synth/func、synth/timing、impl/func、impl/timing(多一层)。
#  本脚本按修改时间从新到旧输出每个日志的末尾 N 行。
#  格式:
#    VMCP_SIM:sim_dir=<path>       —— fileset 目录
#    VMCP_SIM:log_count=<N>        —— 命中的 log 数
#    VMCP_SIM:error=fileset_not_found / dir_missing=1
#    VMCP_SIM_LOG_START:<log_path>
#    VMCP_SIM_LOG_TIME:<修改时间>
#    VMCP_SIM_LOG_LINE:<原行号>|<文本>
#    VMCP_SIM_LOG_END:<log_path>
#    VMCP_SIM_DONE
# --------------------------------------------------------------------------- #

TAIL_SIM_LOGS = """\
set __sim_fs [get_filesets -quiet {run_name}]
if {{$__sim_fs eq ""}} {{
    puts "VMCP_SIM:error=fileset_not_found"
}} else {{
    # Vivado 2019.1 sim fileset 的 DIRECTORY 属性是空的,只能按 layout 约定推:
    # <proj_dir>/<proj_name>.sim/<sim_fs>。这是 Vivado 默认 layout,不可改。
    set __proj [current_project]
    set __sim_dir "[get_property DIRECTORY $__proj]/[get_property NAME $__proj].sim/$__sim_fs"
    puts "VMCP_SIM:sim_dir=$__sim_dir"
    if {{[file isdirectory $__sim_dir]}} {{
        # 目录用 -directory 传,工程路径里有 [ ] 等字符时 glob 才不会当成通配符
        set __logs [list]
        foreach __log [glob -nocomplain -directory $__sim_dir */xsim/*.log */*/xsim/*.log] {{
            if {{[catch {{file mtime $__log}} __mt]}} {{ set __mt 0 }}
            lappend __logs [list $__mt $__log]
        }}
        puts "VMCP_SIM:log_count=[llength $__logs]"
        foreach __item [lsort -integer -decreasing -index 0 $__logs] {{
            set __log [lindex $__item 1]
            puts "VMCP_SIM_LOG_START:$__log"
            set __mt [clock format [lindex $__item 0] -format "%Y-%m-%d %H:%M:%S"]
            puts "VMCP_SIM_LOG_TIME:$__mt"
            if {{[file exists $__log]}} {{
                set __fp [open $__log r]
                set __lines [list]
                while {{[gets $__fp __l] >= 0}} {{
                    lappend __lines $__l
                }}
                close $__fp
                set __total [llength $__lines]
                set __start [expr {{$__total - {tail_n}}}]
                if {{$__start < 0}} {{ set __start 0 }}
                set __ln $__start
                foreach __l [lrange $__lines $__start end] {{
                    incr __ln
                    puts "VMCP_SIM_LOG_LINE:$__ln|$__l"
                }}
            }}
            puts "VMCP_SIM_LOG_END:$__log"
        }}
    }} else {{
        puts "VMCP_SIM:dir_missing=1"
    }}
}}
puts "VMCP_SIM_DONE"
"""


# 仿真用到的 HDL 文件里最近修改的一个,用来判断日志是不是旧的。占位符 {run_name}。
# 仿真文件集的 get_files 会带出设计源文件。查不到就不输出,不影响诊断。
# 输出:VMCP_SIM_SRC:<修改时间,秒>|<路径>
QUERY_SIM_SOURCES = """\
catch {{
    set __newest 0
    set __newest_file ""
    foreach __f [get_files -quiet -of_objects [get_filesets {run_name}] -filter {{IS_ENABLED}}] {{
        if {{![regexp -nocase {{[.](v|vh|sv|svh|vhd|vhdl)$}} $__f]}} {{ continue }}
        if {{![catch {{file mtime $__f}} __mt] && $__mt > $__newest}} {{
            set __newest $__mt
            set __newest_file $__f
        }}
    }}
    if {{$__newest > 0}} {{ puts "VMCP_SIM_SRC:$__newest|$__newest_file" }}
}}
"""


# testbench 自检要看的文件。占位符 {run_name}。
# 仿真文件集的 get_files 会带出设计源文件,去掉设计文件集里也有的才是 testbench。
# 例外:testbench 也可能被放进设计文件集,文件名和仿真顶层同名、又不是设计顶层时算上。
# 查不到就不输出,不影响诊断。
# 输出:VMCP_SIM_TOP:<仿真顶层>、VMCP_SIM_TB:<路径>、
#       VMCP_SIM_INC:<include 目录>、VMCP_SIM_DEF:<宏定义>
QUERY_TESTBENCH_FILES = """\
catch {{
    set __fs [get_filesets {run_name}]
    set __design [list]
    set __design_top ""
    set __top ""
    catch {{ set __top [get_property TOP $__fs] }}
    set __sets [list sources_1]
    catch {{ lappend __sets [get_property SOURCE_SET $__fs] }}
    foreach __set [lsort -unique $__sets] {{
        if {{$__set eq "" || [llength [get_filesets -quiet $__set]] == 0}} {{ continue }}
        foreach __f [get_files -quiet -of_objects [get_filesets $__set]] {{
            lappend __design $__f
        }}
        catch {{ set __design_top [get_property TOP [get_filesets $__set]] }}
    }}
    puts "VMCP_SIM_TOP:$__top"
    foreach __f [get_files -quiet -of_objects $__fs -filter {{IS_ENABLED}}] {{
        if {{![regexp -nocase {{[.](v|vh|sv|svh|vhd|vhdl)$}} $__f]}} {{ continue }}
        if {{[lsearch -exact $__design $__f] >= 0
                && ($__top eq "" || $__top eq $__design_top
                    || [file rootname [file tail $__f]] ne $__top)}} {{ continue }}
        puts "VMCP_SIM_TB:$__f"
    }}
    catch {{ foreach __d [get_property include_dirs $__fs] {{ puts "VMCP_SIM_INC:$__d" }} }}
    catch {{ foreach __d [get_property verilog_define $__fs] {{ puts "VMCP_SIM_DEF:$__d" }} }}
}}
"""


# --------------------------------------------------------------------------- #
#  -scripts_only fallback:launch_simulation 在生成 .bat **之后**、spawn 之前
#  炸时,xsim/*.log 一个都不生成,TAIL_SIM_LOGS 完全拍空。本脚本:
#    1. 如 .bat 集合还没生成,触发 launch_simulation -scripts_only(只会生成行为仿真的)。
#       只有综合后/实现后仿真的目录时不触发,免得拿行为仿真的结果冒充
#    2. 取最近一次的 compile/elaborate/simulate 三步的 .bat / .sh 路径
#  Python 那边拿到列表后,MCP 进程自己 spawn 这几个脚本,捕获 stderr,
#  把 Vivado wrapper 吞掉的真错误暴露出来。
#  格式:
#    VMCP_BAT:sim_dir=<path>
#    VMCP_BAT:scripts_only=already_present / ok / triggering / not_behav
#    VMCP_BAT:scripts_only_failed=<err>     (catch 到 launch_simulation 异常)
#    VMCP_BAT:error=fileset_not_found / dir_missing=1
#    VMCP_BAT_FILE:<step>|<ext>|<path>      (step ∈ compile/elaborate/simulate)
#    VMCP_BAT_DONE
# --------------------------------------------------------------------------- #

LAUNCH_SCRIPTS_AND_GLOB = """\
set __sim_fs [get_filesets -quiet {run_name}]
if {{$__sim_fs eq ""}} {{
    puts "VMCP_BAT:error=fileset_not_found"
}} else {{
    # 同 TAIL_SIM_LOGS:DIRECTORY 属性在 sim fileset 上空,按 layout 约定推。
    set __proj [current_project]
    set __sim_dir "[get_property DIRECTORY $__proj]/[get_property NAME $__proj].sim/$__sim_fs"
    puts "VMCP_BAT:sim_dir=$__sim_dir"
    if {{[file isdirectory $__sim_dir]}} {{
        # Vivado layout 实际是 <sim_fs>/<phase>/xsim/<step>.{{bat,sh}}(三层),
        # 跟 TAIL_SIM_LOGS 的 *.log glob 一致。0.3.16 漏了 /xsim,导致 fallback
        # 永远 glob 空,触发 -scripts_only 但拿不到 .bat,被 0.3.17 实测打出。
        # 综合后/实现后仿真多一层:synth/func/xsim。
        set __pats [list */xsim/compile.bat */xsim/compile.sh \\
            */*/xsim/compile.bat */*/xsim/compile.sh]
        set __existing [glob -nocomplain -directory $__sim_dir {{*}}$__pats]
        if {{[llength $__existing] == 0 && ![file isdirectory "$__sim_dir/behav"]
            && ([file isdirectory "$__sim_dir/synth"] || [file isdirectory "$__sim_dir/impl"])}} {{
            puts "VMCP_BAT:scripts_only=not_behav"
        }} elseif {{[llength $__existing] == 0}} {{
            puts "VMCP_BAT:scripts_only=triggering"
            if {{[catch {{launch_simulation -scripts_only -simset $__sim_fs}} __err]}} {{
                puts "VMCP_BAT:scripts_only_failed=$__err"
            }} else {{
                puts "VMCP_BAT:scripts_only=ok"
            }}
            set __existing [glob -nocomplain -directory $__sim_dir {{*}}$__pats]
        }} else {{
            puts "VMCP_BAT:scripts_only=already_present"
        }}
        # 几种仿真都有脚本时只取最近一次的
        set __bat_dir ""
        set __newest -1
        foreach __f $__existing {{
            if {{![catch {{file mtime $__f}} __mt] && $__mt > $__newest}} {{
                set __newest $__mt
                set __bat_dir [file dirname $__f]
            }}
        }}
        foreach __pat {{compile elaborate simulate}} {{
            foreach __ext {{bat sh}} {{
                if {{$__bat_dir ne "" && [file exists "$__bat_dir/$__pat.$__ext"]}} {{
                    puts "VMCP_BAT_FILE:$__pat|$__ext|$__bat_dir/$__pat.$__ext"
                }}
            }}
        }}
    }} else {{
        puts "VMCP_BAT:dir_missing=1"
    }}
}}
puts "VMCP_BAT_DONE"
"""


# --------------------------------------------------------------------------- #
#  在 **Vivado session 内** exec 单步 .bat。理由:
#    - Vivado 自己 spawn .bat 时不传完整路径,父进程环境(如 Claude 客户端)注入的
#      NoDefaultCurrentDirectoryInExePath 被 Vivado 继承后(存在即生效)导致
#      'compile.bat' not recognized
#    - MCP 进程的 PATH 不含 vivado/bin,Python subprocess 跑 .bat 也会 xvlog
#      not recognized,假阳性误导诊断
#    - **Vivado session 内** PATH 含 vivado/bin,exec cmd /c <完整路径> 既绕开
#      cwd-in-PATH 安全策略,又能让 .bat 内 call xvlog/xelab 找到
#  edge case:Tcl exec 在子进程写过 stderr 时即使 rc=0 也会 catch 抛,要看
#  errorcode 是不是 CHILDSTATUS 才算真失败。
#  格式:
#    VMCP_BAT_RUN:rc=<int>
#    VMCP_BAT_RUN_OUT_START
#    VMCP_BAT_RUN_LINE:<文本>     (合并 stdout+stderr,逐行)
#    VMCP_BAT_RUN_OUT_END
# --------------------------------------------------------------------------- #

RUN_BAT_STEP = """\
set __bat "{bat_path}"
set __out ""
set __rc 0
# .bat 内部 xvlog/xelab 用 **相对路径** 引 .prj / .ini(Vivado 生成时假设
# cwd=xsim_dir)。Vivado launch_simulation 自己 spawn 时会先 cd 进去,我们
# 复刻它,否则 fallback 抓到的"真错"实际是 cwd 错误诱发的假错(0.3.17 实测)。
set __orig_pwd [pwd]
set __xsim_dir [file dirname $__bat]
cd $__xsim_dir
# Windows 跑 .bat 用 cmd /c;Linux 下 glob 到的是 .sh,cmd 不存在,
# 硬编码 cmd /c 会必然 POSIX ENOENT,被误判成"子进程失败"假结论
if {{$::tcl_platform(platform) eq "windows"}} {{
    set __runner [list cmd /c $__bat]
}} else {{
    set __runner [list sh $__bat]
}}
if {{[catch {{exec {{*}}$__runner}} __out __opt]}} {{
    set __ec [dict get $__opt -errorcode]
    if {{[llength $__ec] >= 3 && [lindex $__ec 0] eq "CHILDSTATUS"}} {{
        set __rc [lindex $__ec 2]
    }} elseif {{[lindex $__ec 0] eq "NONE"}} {{
        # rc=0 但子进程写过 stderr,Tcl exec 也抛 error,errorcode=NONE
        set __rc 0
    }} else {{
        # POSIX(exec 自身 spawn 失败)/ CHILDKILLED(被杀,如杀软拦截)等:
        # 子进程没有正常退出码。此前这里被并进 rc=0,fallback 会输出
        # "全部正常退出" 的假结论,把杀软拦截误判成 wrapper 问题。
        set __rc -4
        append __out "\\n(Tcl exec errorcode: $__ec)"
    }}
}}
cd $__orig_pwd
puts "VMCP_BAT_RUN:rc=$__rc"
puts "VMCP_BAT_RUN_OUT_START"
foreach __l [split $__out "\\n"] {{
    puts "VMCP_BAT_RUN_LINE:$__l"
}}
puts "VMCP_BAT_RUN_OUT_END"
"""


# --------------------------------------------------------------------------- #
#  波形(wave)工具 Tcl 片段(0.3.2x)
# --------------------------------------------------------------------------- #

# 解析当前 wcfg 的磁盘路径。
#   - 没有当前 wave_config           → VMCP_WCFG:none
#   - 有 wave_config 但 FILE_PATH 空 → VMCP_WCFG:unsaved(从未存盘,改 XML 无目标)
#   - 有磁盘路径                     → VMCP_WCFG:path=<绝对路径>
# 无 Python 占位符,直接用单花括号。
# ★磁盘路径属性是 FILE_PATH(实测 Vivado 2019.1,list_property 全集:CLASS
#   DISPLAY_LIMIT FILE_PATH HAS_SAMPLES HAS_TIME NAME NEEDS_SAVE)。**不是**
#   FILE_NAME —— 那个属性不存在,get_property FILE_NAME 会报 [Common 17-54]。
RESOLVE_WCFG_PATH = """\
set __wc [current_wave_config]
if {[llength $__wc] == 0} {
    puts "VMCP_WCFG:none"
} else {
    set __f [get_property FILE_PATH $__wc]
    if {$__f eq ""} {
        puts "VMCP_WCFG:unsaved"
    } else {
        puts "VMCP_WCFG:path=$__f"
    }
}
"""

# 重载 wcfg:close -force 后再 open。占位符 {wcfg_path}——**必须传
# to_tcl_path() 转义后的带引号值**(裸路径含空格会被 Tcl 分词、含 $/[ 会触发
# 替换;close 已成功时 open 失败会让用户 wave_config 处于被关闭状态)。
#   - close 漏 -force → [Wavedata 42-26](内存 wave_config 脏,拒绝丢弃)
#   - 同名 wcfg 已 open 时直接 open → [Wavedata 42-52](重复打开),故必须先 close
# close_wave_config 不接受 wcfg 名参数(关的是 current),所以无名直接 close。
# OK 行不内插路径(路径含 $/[ 在双引号里会再替换一次;Python 侧本来就知道路径)。
RELOAD_WCFG = """\
if {{[catch {{close_wave_config -force}} __e]}} {{
    puts "VMCP_RELOAD_ERR:close|$__e"
}} else {{
    if {{[catch {{open_wave_config {wcfg_path}}} __e2]}} {{
        puts "VMCP_RELOAD_ERR:open|$__e2"
    }} else {{
        puts "VMCP_RELOAD_OK:done"
    }}
}}
"""

# 把一批 wave 对象设为 Analog 显示。占位符:
#   {signals_block} —— Python 生成的 `lappend __sigs {<信号>}` 行(每信号一行)
#   {amin} {amax}   —— AnalogMin / AnalogMax(数字字面量)
#   {interp}        —— AnalogInterpolation 值(LINEAR / HOLD)
#   {height}        —— set_property HEIGHT(存盘后叫 CellHeight)
#
# ★信号→wave 对象解析(实测 Vivado 2019.1,两个静默坑):
#   1. get_waves <pattern> 只匹配 DISPLAY_NAME(如 y0[15:0])/glob,**不匹配全路径**
#      /tb/y0;直接传全路径 → 返回空。故先按 DESIGN_OBJECT(=全路径)/FULL_NAME/
#      DISPLAY_NAME 精确匹配 get_waves *,再退回 get_waves glob。
#   2. set_wave_prop 对空对象 **rc=0 静默接受**(不报错!),所以必须先判空再 set,
#      否则"信号没 add"会伪装成成功。
#   wave 属性无 get 接口(get_wave_prop 不存在、report_wave_props 不可捕获),无法
#   Tcl 读回校验 WaveformStyle;工具固定写已验证的 STYLE_ANALOG 值,渲染靠人眼确认。
# 输出:
#   VMCP_ANALOG:sig=<信号>|found=0          —— 解析不到 wave 对象(信号没 add 进波形)
#   VMCP_ANALOG:sig=<信号>|set_err=<msg>    —— set_wave_prop 抛错
#   VMCP_ANALOG:sig=<信号>|ok=<resolved>    —— 设置成功,resolved 为命中的全路径
#   VMCP_ANALOG_DONE
SET_ANALOG_PROPS = """\
set __sigs [list]
{signals_block}
foreach __s $__sigs {{
    set __w ""
    foreach __cand [get_waves -quiet *] {{
        if {{$__s eq [get_property DESIGN_OBJECT $__cand]
             || $__s eq [get_property FULL_NAME $__cand]
             || $__s eq [get_property DISPLAY_NAME $__cand]}} {{
            set __w $__cand
            break
        }}
    }}
    if {{$__w eq ""}} {{
        set __g [get_waves -quiet $__s]
        if {{[llength $__g] > 0}} {{ set __w [lindex $__g 0] }}
    }}
    if {{$__w eq ""}} {{
        puts "VMCP_ANALOG:sig=$__s|found=0"
        continue
    }}
    if {{[catch {{
        set_wave_prop WaveformStyle STYLE_ANALOG $__w
        set_wave_prop AnalogMin {amin} $__w
        set_wave_prop AnalogMax {amax} $__w
        set_wave_prop AnalogInterpolation {interp} $__w
        set_property HEIGHT {height} $__w
    }} __serr]}} {{
        puts "VMCP_ANALOG:sig=$__s|set_err=$__serr"
        continue
    }}
    puts "VMCP_ANALOG:sig=$__s|ok=[get_property DESIGN_OBJECT $__w]"
}}
puts "VMCP_ANALOG_DONE"
"""


CHECK_PRE_BITSTREAM = """\
set __impl [get_runs {impl_run}]
set __status [get_property STATUS $__impl]
set __dir [get_property DIRECTORY $__impl]
set __log "$__dir/runme.log"
set __cw -1
set __samples [list]
if {{[file exists $__log]}} {{
    set __cw 0
    set __fp [open $__log r]
    while {{[gets $__fp __line] >= 0}} {{
        if {{[string match "CRITICAL WARNING:*" $__line]}} {{
            incr __cw
            if {{$__cw <= 10}} {{
                lappend __samples $__line
            }}
        }}
    }}
    close $__fp
}}
puts "VMCP_PRE_BIT:status=$__status,critical_warnings=$__cw"
if {{[catch {{get_property TOP [get_filesets [get_property SRCSET $__impl]]}} __top]}} {{
    puts "VMCP_PRE_BIT_TOP:"
}} else {{
    puts "VMCP_PRE_BIT_TOP:$__top"
}}
foreach __s $__samples {{
    puts "VMCP_PRE_BIT_CW:$__s"
}}
puts "VMCP_PRE_BIT_DONE"
"""

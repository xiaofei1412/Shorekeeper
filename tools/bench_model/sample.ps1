param(
    [Parameter(Mandatory)][int]$ModelPid,
    [Parameter(Mandatory)][string]$OutputFile,
    [ValidateRange(1, 60)][int]$IntervalSeconds = 2
)

$ErrorActionPreference = 'Stop'
while (Get-Process -Id $ModelPid -ErrorAction SilentlyContinue) {
    try {
        $timestamp = [datetime]::UtcNow.ToString('o')
        $memory = Get-CimInstance Win32_PerfFormattedData_PerfOS_Memory
        $cpu = Get-CimInstance Win32_PerfFormattedData_PerfOS_Processor -Filter "Name='_Total'"
        $disk = Get-CimInstance Win32_PerfFormattedData_PerfDisk_LogicalDisk -Filter "Name='E:'"
        $model = Get-CimInstance Win32_PerfFormattedData_PerfProc_Process -Filter "IDProcess=$ModelPid"
        $gpu = Get-CimInstance Win32_PerfFormattedData_GPUPerformanceCounters_GPUAdapterMemory
        $processGpu = Get-CimInstance Win32_PerfFormattedData_GPUPerformanceCounters_GPUProcessMemory -Filter "Name LIKE 'pid_$($ModelPid)_%'"
        $nvidia = & nvidia-smi.exe --query-gpu=memory.used,memory.free,utilization.gpu,temperature.gpu,clocks.current.graphics,pstate,clocks_event_reasons.hw_thermal_slowdown,clocks_event_reasons.sw_thermal_slowdown,power.draw --format=csv,noheader,nounits
        $power = Get-CimInstance Win32_PerfFormattedData_PerfOS_PagingFile -Filter "Name='_Total'"
        $record = [ordered]@{
            utc = $timestamp
            available_ram_bytes = $memory.AvailableBytes
            committed_ram_bytes = $memory.CommittedBytes
            pages_in_per_s = $memory.PagesInputPersec
            pages_out_per_s = $memory.PagesOutputPersec
            hard_reads_per_s = $memory.PageReadsPersec
            pagefile_usage_pct = $power.PercentUsage
            disk_e_read_bytes_per_s = $disk.DiskReadBytesPersec
            cpu_pct = $cpu.PercentProcessorTime
            process_working_set_bytes = $model.WorkingSet
            process_private_bytes = $model.PrivateBytes
            process_cpu_pct = $model.PercentProcessorTime / [Environment]::ProcessorCount
            gpu_adapters = @($gpu | Select-Object Name, DedicatedUsage, SharedUsage)
            model_gpu = @($processGpu | Select-Object Name, DedicatedUsage, SharedUsage)
            nvidia_csv = @($nvidia)
        }
    } catch {
        $record = @{ utc = [datetime]::UtcNow.ToString('o'); error = $_.Exception.Message }
    }
    $record | ConvertTo-Json -Depth 4 -Compress | Add-Content -LiteralPath $OutputFile -Encoding utf8
    Start-Sleep -Seconds $IntervalSeconds
}

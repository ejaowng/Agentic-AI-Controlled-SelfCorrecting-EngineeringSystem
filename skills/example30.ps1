# Set execution policy if needed:
# Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser

# Configuration
$deviceId = "R5CY204VN4R"
$ping_IP = "10.109.0.226"
$iperf_server_ip = "10.109.0.226"
$max_failed_pings = 100
$ping_interval = 1
$phoneNumber = "8177713403"
$successPingThreshold = 10
$PCI = "27"
$BigLoopCount = 1
$time_in_airplane_mode = 15
$iperf_port = 9006
$iperf_time = 60

# Directory to store logs
$logDir = "C:\Users\VZ_LB3\Desktop\DT-Logs"
$adb_cmd = "C:\platform-tools\adb.exe"

# Function to send ADB commands
function Send-AdbCommands {
    param (
        [string]$deviceId,
        [string[]]$inputs,
        [string]$logFilename
    )
 
    foreach ($input in $inputs) {
        C:\platform-tools\adb.exe -s $deviceId shell input text $input
        C:\platform-tools\adb.exe -s $deviceId shell input keyevent 62  # Space
    }
 
    if (-not [string]::IsNullOrEmpty($logFilename)) {
        C:\platform-tools\adb.exe -s $deviceId shell input text $logFilename
    }
    C:\platform-tools\adb.exe -s $deviceId shell input keyevent 66  # Enter
}
 
# Function to invoke ADB command loop
function Invoke-AdbCommandLoop {
    param (
        [string]$Text,
        [int]$LoopCount,
        [array]$Inputs,
        [int]$SleepSeconds,
        [string]$deviceId,
        [string]$id,
        [string]$PCI
    )
 
    for ($i = 1; $i -le $LoopCount; $i++) {
        $currentDate = Get-Date -Format "yyyy-MM-dd-HH-mm-ss"
        $LogFilename = $id + "_" + $PCI + "_" + $currentDate + ".txt"
        Send-AdbCommands -deviceId $deviceId -inputs $Inputs -logFilename $LogFilename
        Write-Host "$Text (Loop $i of $LoopCount)"
 
        # Countdown Timer
        for ($j = $SleepSeconds; $j -ge 0; $j--) {
            Write-Host "$j seconds left until next step..." -NoNewline
            Start-Sleep -Seconds 1
            Write-Host "`r" -NoNewline
        }
 
        Write-Host "Downloading logs to $logDir..."
        C:\platform-tools\adb.exe -s $deviceId pull "/sdcard/download/$LogFilename" $logDir
    }
}
 
# Enable "stay awake" feature
C:\platform-tools\adb.exe -s $deviceId shell settings put global stay_on_while_plugged_in 3
 
# Ping test loop
 
for ($k = 1; $k -le $BigLoopCount; $k++) {
    # Disable Airplane Mode
    C:\platform-tools\adb.exe -s $deviceId shell cmd connectivity airplane-mode disable
    echo "$deviceId airplane mode disabled, waiting for 10 successful pings..."
	$successCount = 0
	#possible location to add turn off AP mode
	$failCount = 0
	while ($successCount -lt $successPingThreshold -and $failCount -lt $max_failed_pings) {
		$pingResult = C:\platform-tools\adb.exe -s $deviceId shell ping -c 1 -i $ping_interval $ping_IP
 
		if ($pingResult -match "bytes from") {
			$successCount++
			Write-Host "Ping success ($successCount/$successPingThreshold)"
		} else {
			$failCount++
		}
 
		if ($successCount -eq $successPingThreshold) {
			C:\platform-tools\adb.exe -s $deviceId shell am start -n com.termux/.app.TermuxActivity
			Start-Sleep -Seconds 2
			# Send ping commands
			$pingInputs1 = @("cd", "/sdcard/download")
			Send-AdbCommands -deviceId $deviceId -inputs $pingInputs1 -logFilename ""
 
			$pingInputs2 = @( "ping","-w","60", $ping_IP, "'|tee '")
			Invoke-AdbCommandLoop -Text "Running ping test" -LoopCount 1 -Inputs $pingInputs2 -SleepSeconds 65 -deviceId $deviceId -id "ping" -PCI $PCI
 
			# Send iperf3 download test commands
			$iperfDLInputs = @("iperf3", "-c", $iperf_server_ip,"--timestamps", "-t", $iperf_time, "-p", $iperf_port,"-i","1", "-V", "-R", "'--logfile '")
			Invoke-AdbCommandLoop -Text "Running DL THRP test" -LoopCount 1 -Inputs $iperfDLInputs -SleepSeconds ($iperf_time + 5) -deviceId $deviceId -id "DL_THRP" -PCI $PCI
 
			# Send iperf3 upload test commands
			$iperfULInputs = @("iperf3", "-c", $iperf_server_ip,"--timestamps", "-t", $iperf_time, "-p", $iperf_port,"-i","1", "-V",  "'--logfile '")
			Invoke-AdbCommandLoop -Text "Running UL THRP test" -LoopCount 1 -Inputs $iperfULInputs -SleepSeconds ($iperf_time + 5) -deviceId $deviceId -id "UL_THRP" -PCI $PCI
			
			for ($i = 1; $i -le 3; $i++) {
				# Initiate voice call
				Write-Host "Initiating voice call to $phoneNumber..."
				C:\platform-tools\adb.exe -s $deviceId shell am start -a android.intent.action.CALL -d tel:$phoneNumber
				Start-Sleep -Seconds 30
				C:\platform-tools\adb.exe -s $deviceId shell input keyevent 6  # End Call
				Write-Host "Call ended."
			}
			
			}
		}
	#turn on AP mode
	#add a wait timer for 30 s
    # Enable Airplane Mode
    # Enable Airplane Mode
    C:\platform-tools\adb.exe -s $deviceId shell cmd connectivity airplane-mode enable
    echo "$deviceId airplane mode enabled for $time_in_airplane_mode seconds"
 
    # Countdown Timer for Airplane Mode
    for ($j = $time_in_airplane_mode; $j -ge 0; $j--) {
        Write-Host "$j seconds left in airplane mode..." -NoNewline
        Start-Sleep -Seconds 1
        Write-Host "`r" -NoNewline
    }
}

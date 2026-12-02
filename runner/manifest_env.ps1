function Resolve-TargetEnvironment {
    param(
        [object]$EnvMap,
        [hashtable]$Values,
        [string]$Kind = 'active_demo'
    )

    $result = [ordered]@{}
    if ($null -eq $EnvMap) {
        return $result
    }
    foreach ($entry in $EnvMap.PSObject.Properties) {
        if ($Values.ContainsKey($entry.Name)) {
            $result[[string]$entry.Value] = [string]$Values[$entry.Name]
        }
    }
    return $result
}

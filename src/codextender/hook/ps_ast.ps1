# Parses a PowerShell command line (stdin) with the real parser and prints a
# JSON model of its commands. Nothing is executed. Used by powershell.py.
$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = [Text.Encoding]::UTF8
[Console]::OutputEncoding = [Text.Encoding]::UTF8
Add-Type -AssemblyName System.Management.Automation -ErrorAction SilentlyContinue
$src = [Console]::In.ReadToEnd()
$tok = $null; $err = $null
$ast = [System.Management.Automation.Language.Parser]::ParseInput($src, [ref]$tok, [ref]$err)

function New-Word($t, $d, $v, $s, $g) {
    @{ t = [string]$t; d = [bool]$d; v = @($v); s = @($s); g = [bool]$g }
}
function New-Unsupported($why) { @{ u = [string]$why; argv = @(); assigns = @(); redirects = @() } }

function ConvertTo-WordModel($e) {
    $A = [System.Management.Automation.Language.StringConstantExpressionAst]
    if ($e -is $A) {
        $glob = ($e.StringConstantType -eq 'BareWord') -and ($e.Value -match '[*?\[]')
        return (New-Word $e.Value $false @() @() $glob)
    }
    if ($e -is [System.Management.Automation.Language.ConstantExpressionAst]) {
        return (New-Word ([string]$e.Value) $false @() @() $false)
    }
    if ($e -is [System.Management.Automation.Language.ExpandableStringExpressionAst]) {
        $vars = @(); $subs = @()
        foreach ($n in $e.NestedExpressions) {
            $w = ConvertTo-WordModel $n
            $vars += $w.v; $subs += $w.s
        }
        return (New-Word $e.Value ($e.NestedExpressions.Count -gt 0) $vars $subs $false)
    }
    if ($e -is [System.Management.Automation.Language.VariableExpressionAst]) {
        if ($e.Splatted) { throw 'splatting' }
        $p = $e.VariablePath.UserPath
        if ($p -in 'true', 'false', 'null') { return (New-Word ('$' + $p) $false @() @() $false) }
        if ($p -like 'env:*') { $name = 'env:' + $p.Substring(4) } else { $name = $p }
        return (New-Word ('$' + $p) $true @($name) @() $false)
    }
    if ($e -is [System.Management.Automation.Language.ParenExpressionAst]) {
        return (New-Word '' $true @() @(, (ConvertTo-StatementUnits $e.Pipeline)) $false)
    }
    if ($e -is [System.Management.Automation.Language.SubExpressionAst]) {
        $u = @(); foreach ($st in $e.SubExpression.Statements) { $u += ConvertTo-StatementUnits $st }
        return (New-Word '' $true @() @(, $u) $false)
    }
    if ($e -is [System.Management.Automation.Language.ArrayExpressionAst]) {
        $u = @(); foreach ($st in $e.SubExpression.Statements) { $u += ConvertTo-StatementUnits $st }
        return (New-Word '' $true @() @(, $u) $false)
    }
    if ($e -is [System.Management.Automation.Language.InvokeMemberExpressionAst]) { throw 'method call' }
    if ($e -is [System.Management.Automation.Language.MemberExpressionAst]) {
        if ($e.Static -or -not ($e.Member -is $A)) { throw 'member access' }
        $w = ConvertTo-WordModel $e.Expression
        return (New-Word ($w.t + '.' + $e.Member.Value) $true $w.v $w.s $false)
    }
    if ($e -is [System.Management.Automation.Language.ArrayLiteralAst]) {
        $parts = @(); $vars = @(); $subs = @(); $d = $false
        foreach ($x in $e.Elements) {
            $w = ConvertTo-WordModel $x
            $parts += $w.t; $vars += $w.v; $subs += $w.s; $d = $d -or $w.d
        }
        return (New-Word ($parts -join ',') $d $vars $subs $false)
    }
    throw ('expression ' + $e.GetType().Name)
}

function ConvertTo-RedirectionModels($redirections) {
    $redirs = @()
    foreach ($r in $redirections) {
        if ($r -is [System.Management.Automation.Language.FileRedirectionAst]) {
            $op = if ($r.Append) { '>>' } else { '>' }
            $redirs += , @{ op = $op; target = (ConvertTo-WordModel $r.Location) }
        } else {
            $redirs += , @{ op = '>&'; target = (New-Word '1' $false @() @() $false) }
        }
    }
    return @($redirs)
}

function ConvertTo-CommandUnit($c) {
    if ($c.InvocationOperator -ne 'Unknown') { return (New-Unsupported 'invocation operator') }
    $argv = @()
    foreach ($el in $c.CommandElements) {
        if ($el -is [System.Management.Automation.Language.CommandParameterAst]) {
            $argv += , (New-Word ('-' + $el.ParameterName) $false @() @() $false)
            if ($null -ne $el.Argument) { $argv += , (ConvertTo-WordModel $el.Argument) }
        } else {
            $argv += , (ConvertTo-WordModel $el)
        }
    }
    $redirs = ConvertTo-RedirectionModels $c.Redirections
    @{ argv = @($argv); assigns = @(); redirects = @($redirs) }
}

function ConvertTo-StatementUnits($st) {
    $out = @()
    if ($st -is [System.Management.Automation.Language.PipelineAst]) {
        foreach ($el in $st.PipelineElements) {
            if ($el -is [System.Management.Automation.Language.CommandAst]) {
                $out += , (ConvertTo-CommandUnit $el)
            } elseif ($el -is [System.Management.Automation.Language.CommandExpressionAst]) {
                $out += , @{ expr = (ConvertTo-WordModel $el.Expression); argv = @(); assigns = @(); redirects = @(ConvertTo-RedirectionModels $el.Redirections) }
            } else { $out += , (New-Unsupported ('pipeline element ' + $el.GetType().Name)) }
        }
        return $out
    }
    if ($st -is [System.Management.Automation.Language.AssignmentStatementAst]) {
        if ($st.Operator -ne 'Equals') { return @(, (New-Unsupported 'compound assignment')) }
        $l = $st.Left
        if (-not ($l -is [System.Management.Automation.Language.VariableExpressionAst])) {
            return @(, (New-Unsupported 'assignment target'))
        }
        $p = $l.VariablePath.UserPath
        $isEnv = $p -like 'env:*'
        $name = if ($isEnv) { $p.Substring(4) } else { $p }
        $r = $st.Right
        if ($r -is [System.Management.Automation.Language.CommandExpressionAst]) {
            $val = ConvertTo-WordModel $r.Expression
        } elseif ($r -is [System.Management.Automation.Language.PipelineAst] -and
            $r.PipelineElements.Count -eq 1 -and
            $r.PipelineElements[0] -is [System.Management.Automation.Language.CommandExpressionAst]) {
            $val = ConvertTo-WordModel $r.PipelineElements[0].Expression
        } else {
            $val = New-Word '' $true @() @(, (ConvertTo-StatementUnits $r)) $false
        }
        return @(, @{ argv = @(); assigns = @(, @{ name = $name; env = $isEnv; value = $val }); redirects = @() })
    }
    if ($st -is [System.Management.Automation.Language.PipelineChainAst]) {
        $out += ConvertTo-StatementUnits $st.LhsPipelineChain
        $out += ConvertTo-StatementUnits $st.RhsPipeline
        return $out
    }
    return @(, (New-Unsupported ('statement ' + $st.GetType().Name)))
}

$units = @()
try {
    if ($err.Count -gt 0) {
        $units = @(, (New-Unsupported 'parse error'))
    } elseif ($null -ne $ast.BeginBlock -or $null -ne $ast.ProcessBlock -or $null -ne $ast.ParamBlock -or
              $null -ne $ast.DynamicParamBlock -or $ast.UsingStatements.Count -gt 0 -or
              ($null -ne $ast.EndBlock -and $ast.EndBlock.Traps.Count -gt 0)) {
        $units = @(, (New-Unsupported 'script structure'))
    } else {
        foreach ($st in $ast.EndBlock.Statements) { $units += ConvertTo-StatementUnits $st }
    }
} catch {
    $units = @(, (New-Unsupported ([string]$_.Exception.Message)))
}
ConvertTo-Json -InputObject @($units) -Depth 60 -Compress

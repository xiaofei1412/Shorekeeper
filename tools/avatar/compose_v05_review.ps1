param(
    [Parameter(Mandatory)][string]$AssetDir,
    [Parameter(Mandatory)][string]$ReportDir
)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing

function New-Ink([string]$Hex) {
    [Drawing.SolidBrush]::new([Drawing.ColorTranslator]::FromHtml($Hex))
}

function New-Label([single]$Size, [Drawing.FontStyle]$Style = 'Regular') {
    [Drawing.Font]::new('Microsoft YaHei UI', $Size, $Style, [Drawing.GraphicsUnit]::Pixel)
}

function Save-Sheet([string]$Name, [int]$Width, [int]$Height, [scriptblock]$Paint) {
    $path = Join-Path $AssetDir $Name
    $bitmap = [Drawing.Bitmap]::new($Width, $Height)
    $graphics = [Drawing.Graphics]::FromImage($bitmap)
    try {
        $graphics.Clear([Drawing.ColorTranslator]::FromHtml('#edf3f6'))
        $graphics.InterpolationMode = 'HighQualityBicubic'
        $graphics.SmoothingMode = 'AntiAlias'
        $graphics.TextRenderingHint = 'AntiAliasGridFit'
        & $Paint $graphics
        $stream = [IO.File]::Open($path, [IO.FileMode]::CreateNew)
        try { $bitmap.Save($stream, [Drawing.Imaging.ImageFormat]::Png) }
        finally { $stream.Dispose() }
    } finally {
        $graphics.Dispose()
        $bitmap.Dispose()
    }
    Get-FileHash -LiteralPath $path
}

function Draw-Shot($Graphics, [string]$Path, [Drawing.Rectangle]$Rect, $ColorAttributes) {
    $image = [Drawing.Image]::FromFile($Path)
    try {
        $Graphics.FillRectangle($panel, $Rect)
        $Graphics.DrawImage($image, $Rect, 0, 0, $image.Width, $image.Height, 'Pixel', $ColorAttributes)
    } finally { $image.Dispose() }
}

function Draw-VersionPair($Graphics, $Shot, $ColorAttributes) {
    $Graphics.DrawString($Shot.Label, $heading, $dark, [single]$Shot.X, [single]($Shot.Y - 63))
    foreach ($edition in @(
        @{ Dir=$baselineDir; X=$Shot.X; Label='v04' },
        @{ Dir=$AssetDir; X=($Shot.X + $Shot.W + 12); Label='v05' }
    )) {
        $Graphics.DrawString($edition.Label, $label, $muted, [single]$edition.X, [single]($Shot.Y - 29))
        $rect = [Drawing.Rectangle]::new($edition.X, $Shot.Y, $Shot.W, $Shot.H)
        Draw-Shot $Graphics (Join-Path $edition.Dir $Shot.File) $rect $ColorAttributes
    }
}

$baselineDir = Join-Path $ReportDir 'v04'
$torsoDir = Join-Path $ReportDir 'torso'
$sections = (Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $ReportDir 'sections.json') |
    ConvertFrom-Json).source.sections
$torsoFrames = (Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $torsoDir 'renders.json') |
    ConvertFrom-Json).renders
$marks = [ordered]@{
    bust = @{ Label='胸围'; Color='#184a83' }
    underbust = @{ Label='胸下围'; Color='#835627' }
    waist = @{ Label='腰围'; Color='#1d6858' }
    hip = @{ Label='臀围'; Color='#6a4380' }
}
foreach ($key in $marks.Keys) {
    if ($sections.$key.status -ne 'measured') { throw "Missing measured section: $key" }
}
foreach ($name in 'comparison.png', 'silhouettes.png', 'torso-sections.png') {
    if (Test-Path -LiteralPath (Join-Path $AssetDir $name)) { throw "Review image exists: $name" }
}

$fullViews = @(
    @{ File='front.png'; Label='正面'; X=32; Y=146; W=270; H=324 },
    @{ File='side.png'; Label='侧面'; X=624; Y=146; W=270; H=324 },
    @{ File='back.png'; Label='背面'; X=1216; Y=146; W=270; H=324 }
)
$portrait = @{ File='portrait.png'; Label='四分之三侧前 · 头肩'; X=449; Y=572; W=445; H=445 }
$dark = New-Ink '#263746'
$muted = New-Ink '#536472'
$panel = New-Ink '#aabac5'
$title = New-Label 30 Bold
$heading = New-Label 25 Bold
$label = New-Label 20
$silhouette = [Drawing.Imaging.ImageAttributes]::new()
try {
    $flat = [Drawing.Imaging.ColorMatrix]::new()
    $flat.Matrix00 = $flat.Matrix11 = $flat.Matrix22 = 0
    $flat.Matrix40 = 0.12
    $flat.Matrix41 = 0.17
    $flat.Matrix42 = 0.23
    $silhouette.SetColorMatrix($flat)

    Save-Sheet 'comparison.png' 1800 1049 {
        param($g)
        $g.DrawString('原创角色灰模  v04 / v05', $title, $dark, [single]30, [single]20)
        foreach ($shot in ($fullViews + @($portrait))) { Draw-VersionPair $g $shot $null }
    }
    Save-Sheet 'silhouettes.png' 1800 502 {
        param($g)
        $g.DrawString('整身剪影  v04 / v05', $title, $dark, [single]30, [single]20)
        foreach ($shot in $fullViews) { Draw-VersionPair $g $shot $silhouette }
    }
    Save-Sheet 'torso-sections.png' 1520 732 {
        param($g)
        $g.DrawString('v05 躯干截面', $title, $dark, [single]30, [single]20)
        $panels = @(
            @{ View='torso-front'; Axis='x'; CameraIndex=0; Label='正面宽度'; X=32 },
            @{ View='torso-side'; Axis='y'; CameraIndex=1; Label='侧面深度'; X=624 }
        )
        $top = 112
        $size = 564
        foreach ($plot in $panels) {
            $frame = $torsoFrames | Where-Object view -eq $plot.View
            $center = $frame.target_m[$plot.CameraIndex]
            $pixelsPerMeter = $size / $frame.ortho_scale_m
            $g.DrawString($plot.Label, $heading, $dark, [single]$plot.X, [single]72)
            $rect = [Drawing.Rectangle]::new($plot.X, $top, $size, $size)
            Draw-Shot $g (Join-Path $torsoDir $frame.file) $rect $null
            foreach ($key in $marks.Keys) {
                $section = $sections.$key
                $bounds = $section.bounds_m.($plot.Axis)
                $x1 = [single]($plot.X + $size / 2 + ($bounds[0] - $center) * $pixelsPerMeter)
                $x2 = [single]($plot.X + $size / 2 + ($bounds[1] - $center) * $pixelsPerMeter)
                $y = [single]($top + $size / 2 + ($frame.target_m[2] - $section.z_m) * $pixelsPerMeter)
                $pen = [Drawing.Pen]::new([Drawing.ColorTranslator]::FromHtml($marks[$key].Color), 3)
                try {
                    $g.DrawLine($pen, $x1, $y, $x2, $y)
                    $g.DrawLine($pen, $x1, [single]($y-7), $x1, [single]($y+7))
                    $g.DrawLine($pen, $x2, [single]($y-7), $x2, [single]($y+7))
                } finally { $pen.Dispose() }
            }
        }
        $legendY = 148
        foreach ($key in $marks.Keys) {
            $section = $sections.$key
            $mark = $marks[$key]
            $ink = New-Ink $mark.Color
            try {
                $g.DrawString(('{0}  {1:0.0} cm' -f $mark.Label, (100 * $section.perimeter_m)),
                    $heading, $ink, [single]1212, [single]$legendY)
            } finally { $ink.Dispose() }
            $g.DrawString(('离地  {0:0.0} cm' -f (100 * $section.z_m)),
                $label, $muted, [single]1212, [single]($legendY + 38))
            $g.DrawString(('宽 {0:0.0}  ·  深 {1:0.0} cm' -f (100 * $section.width_m), (100 * $section.depth_m)),
                $label, $muted, [single]1212, [single]($legendY + 65))
            $legendY += 122
        }
    }
} finally {
    $silhouette.Dispose()
    $label.Dispose()
    $heading.Dispose()
    $title.Dispose()
    $panel.Dispose()
    $muted.Dispose()
    $dark.Dispose()
}

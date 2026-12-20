"""English messages for photos, Looks, local files and icons."""

EN = {
    # Photos
    '相机返回的存储卡目录不完整，请刷新。': 'The camera returned an incomplete memory card listing. Refresh and try again.',
    '相机返回的照片信息不完整。': 'The camera returned incomplete photo information.',
    '相机返回的文件名或时间不完整。': 'The camera returned an incomplete file name or timestamp.',
    '相机返回的文件信息不完整。': 'The camera returned incomplete file information.',
    '存储卡中的照片文件名不适用于 Windows。': 'A photo on the memory card has a file name that Windows cannot use.',
    '已取消读取。': 'Scan canceled.',
    '未找到照片，请检查相机存储卡。': 'No photos found. Check the camera’s memory card.',
    '已停止读取': 'Scan stopped',
    '读取完成': 'Scan complete',
    '照片不在当前列表中，请刷新后重新选择。': 'The photo is no longer on the list. Refresh and select it again.',
    '照片已变化，请刷新后重新选择。': 'The photo has changed. Refresh and select it again.',
    '机身未提供有效的原片大小。': 'The camera did not provide a valid size for the original file.',
    '下载完成': 'Download complete',
    '已取消下载': 'Download canceled',
    '原片长度不符。': 'The downloaded file size does not match the original.',
    '原片格式与文件名不符。': 'The original file format does not match its extension.',

    # CUBE files
    'CUBE 文件超过 32 MiB': 'The CUBE file exceeds 32 MiB.',
    'CUBE 文件必须是 UTF-8 或 ASCII 文本': 'The CUBE file must be UTF-8 or ASCII text.',
    '不支持一维或混合 LUT，请导出纯三维 CUBE': '1D and mixed LUTs are not supported. Export a 3D-only CUBE file.',
    'CUBE 的 LUT_3D_SIZE 必须是 2–65 的整数': 'LUT_3D_SIZE must be an integer from 2 to 65.',
    '不能混用 LUT_3D_INPUT_RANGE 和 DOMAIN_MIN/MAX': 'Do not use LUT_3D_INPUT_RANGE with DOMAIN_MIN or DOMAIN_MAX.',
    'CUBE 缺少 LUT_3D_SIZE': 'The CUBE file is missing LUT_3D_SIZE.',
    '滤镜名称须为 1–64 个字母、数字、下划线、短横线或空格，不能全为空格': (
        'Use 1–64 letters, digits, underscores, hyphens or spaces for the Look name. It cannot be all spaces.'
    ),
    'Look ID 必须为 32 位无符号整数': 'The Look ID must be an unsigned 32-bit integer.',
    '无法识别 CUBE 声明的基础风格。': 'The CUBE file specifies an unknown base style.',

    # Look files and metadata
    '滤镜图标必须是 180 × 90 的单色 BMP。': 'The Look icon must be a 180 × 90 monochrome BMP.',
    '只支持可下载的照片滤镜，不支持内置风格和视频 LUT。': (
        'Only downloadable photo Looks are supported, not built-in styles or video LUTs.'
    ),
    '滤镜 ID 无效或属于内置风格。': 'The Look ID is invalid or reserved for a built-in style.',
    '滤镜名称须为 1–64 位英文字母、数字、空格、短横线或下划线。': (
        'Use 1–64 characters for the Look name: A–Z, a–z, digits, spaces, hyphens or underscores.'
    ),
    '滤镜包中的 LUT 必须为 17³。其他尺寸请用 .cube 文件导入。': (
        'The LUT in a Look package must be 17³. For other sizes, import a .cube file.'
    ),
    'LUT 与滤镜包中的 ID 不一致。': 'The LUT and the Look package have different IDs.',
    'LUT 与滤镜包中的名称不一致。': 'The LUT and the Look package have different names.',
    'LUT 与滤镜包中的基础风格不一致。': 'The LUT and the Look package have different base styles.',
    '照片滤镜包超过 1 MiB。': 'The photo Look package exceeds 1 MiB.',
    '滤镜包不完整或格式不正确。': 'The Look package is incomplete or incorrectly formatted.',
    '请选择只包含一个滤镜的文件。': 'Choose a file that contains just one Look.',
    '需要包含名称、LUT、图标和风格信息的完整照片滤镜包。': (
        'Choose a complete photo Look package with a name, LUT, icon and style information.'
    ),
    '请选择 .cube、.q3look 或照片滤镜 .bin 文件。': 'Choose a .cube, .q3look or photo Look .bin file.',
    '名称限 1–64 位英文字母、数字、空格、短横线和下划线。': (
        'Use 1–64 characters for the name: A–Z, a–z, digits, spaces, hyphens or underscores.'
    ),
    '不能使用内置或无效的滤镜 ID。': 'Choose a valid Look ID that is not reserved for a built-in style.',
    'CUBE 的基础风格须为 Standard 或 Monochrome。': 'The CUBE base style must be Standard or Monochrome.',
    '滤镜名称格式无效。': 'Invalid Look name format.',
    '滤镜属性数据不完整。': 'The Look property data is incomplete.',

    # Icons
    'Windows 无法创建图标画布。': 'Windows could not create the icon canvas.',
    'Windows 无法绘制图标。': 'Windows could not draw the icon.',
    '图标没有可见文字。': 'The icon has no visible text.',
    '图标请输入 1–4 位英文字母或数字。': 'Enter 1–4 letters (A–Z, a–z) or digits for the icon.',

    # Camera Look operations
    '已从相机刷新滤镜列表。': 'Look list refreshed from the camera.',
    '不支持的相机操作。': 'Unsupported camera operation.',
    '相机返回的滤镜容量异常，请重新连接。': 'The camera reported an invalid Look capacity. Reconnect and try again.',
    '相机 Wi-Fi 已断开，本次会话已结束。': 'The camera’s Wi-Fi connection was lost. The session has ended.',
    '相机列表已变化。请重新选择滤镜，未执行原操作。': (
        'The camera’s Look list has changed. No action was taken. Select the Look again.'
    ),
    '只能操作下载的照片滤镜，不能操作内置风格或未知记录。': (
        'This action is only available for downloaded photo Looks, not built-in styles or unknown entries.'
    ),
    '无法读取所选文件，请检查文件和访问权限。': 'Cannot read the selected file. Check the file and its permissions.',
    '机身滤镜表与 Q3 43 不符，未提交更改。': 'The camera’s Look list does not match the Q3 43. No changes were sent.',
    '已取消，未提交更改。': 'Canceled. No changes were sent.',
    '相机没有剩余位置，未写入。': 'No Look slots are available on the camera. Nothing was written.',
    '相机中已有相同名称或 ID 的滤镜，未覆盖。': (
        'A Look with this name or ID is already on the camera. Nothing was overwritten.'
    ),
    '没有可用的下载记录编号，未写入。': 'No record number is available for a new Look. Nothing was written.',
    '导入': 'Import',
    '删除': 'Delete',
    '机身不提供图标（0xA801），可改为导出 .cube。': 'The camera did not provide an icon (0xA801). Export a .cube file instead.',
    '机身未提供该属性。': 'The camera did not provide this property.',
    '机身 LUT 与选中滤镜的 ID 不符。': 'The camera’s LUT ID does not match the selected Look ID.',
    '导出文件名应以 .cube 或 .q3look 结尾。': 'The export file name must end in .cube or .q3look.',
    '相机数据超过单个滤镜包的大小上限。': 'The camera data exceeds the size limit for a single Look package.',
    '已取消导出。': 'Export canceled.',
    '无法保存滤镜，请检查目标位置和文件权限。': 'Cannot save the Look. Check the destination and file permissions.',
}

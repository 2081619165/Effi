"""识别 DOCX 印章采集区域的文字标签。"""

import re


def collection_label(text):
    return bool(re.search(r"(?:印章|签章|签名|个人章).{0,12}(?:采集|填报)", re.sub(r"\s+", "", text)))

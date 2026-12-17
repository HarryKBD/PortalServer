"""
airport_data — 공항 코드 마스터 데이터 (flight monitor 계열 공용)

- AIRPORTS: 자동완성 검색용 리스트 [{code, ko, en}] (한글명/영어명 부분 일치 검색)
- AIRPORT_CITY: 코드 → 한글 도시명 매핑 (Discord 알림 표시 등 기존 용도)

공항을 추가/수정할 때는 이 파일만 수정하면 됩니다.
(crawlers: scripts/flight_watch2.py 가 이 모듈을 import 하여 사용)
"""
from __future__ import annotations

# IATA 3글자 코드, 한글 도시명, 영어명 — 지역별 그룹
AIRPORTS: list[dict[str, str]] = [
    # 한국
    {"code": "ICN", "ko": "인천", "en": "Incheon"},
    {"code": "GMP", "ko": "김포", "en": "Gimpo"},
    {"code": "PUS", "ko": "부산", "en": "Busan"},
    {"code": "CJU", "ko": "제주", "en": "Jeju"},
    # 중국
    {"code": "YNT", "ko": "연태", "en": "Yantai"},
    {"code": "KWE", "ko": "구이양", "en": "Guiyang"},
    {"code": "HRB", "ko": "할빈", "en": "Harbin"},
    {"code": "TAO", "ko": "청도", "en": "Qingdao"},
    {"code": "DLC", "ko": "대련", "en": "Dalian"},
    {"code": "SHE", "ko": "선양", "en": "Shenyang"},
    {"code": "CGQ", "ko": "창춘", "en": "Changchun"},
    {"code": "YNJ", "ko": "옌지(연길)", "en": "Yanji"},
    {"code": "WEH", "ko": "웨이하이", "en": "Weihai"},
    {"code": "TNA", "ko": "지난", "en": "Jinan"},
    {"code": "PEK", "ko": "베이징", "en": "Beijing (Capital)"},
    {"code": "PKX", "ko": "베이징(대흥)", "en": "Beijing (Daxing)"},
    {"code": "PVG", "ko": "상하이(푸동)", "en": "Shanghai (Pudong)"},
    {"code": "SHA", "ko": "상하이(훙차오)", "en": "Shanghai (Hongqiao)"},
    {"code": "CAN", "ko": "광저우", "en": "Guangzhou"},
    {"code": "SZX", "ko": "선전", "en": "Shenzhen"},
    {"code": "CTU", "ko": "청두", "en": "Chengdu (Shuangliu)"},
    {"code": "TFU", "ko": "청두", "en": "Chengdu (Tianfu)"},
    {"code": "XIY", "ko": "시안", "en": "Xi'an"},
    {"code": "CGO", "ko": "정저우", "en": "Zhengzhou"},
    {"code": "WUH", "ko": "우한", "en": "Wuhan"},
    {"code": "CSX", "ko": "창사", "en": "Changsha"},
    {"code": "NKG", "ko": "난징", "en": "Nanjing"},
    {"code": "HGH", "ko": "항저우", "en": "Hangzhou"},
    {"code": "NGB", "ko": "닝보", "en": "Ningbo"},
    {"code": "XMN", "ko": "샤먼", "en": "Xiamen"},
    {"code": "FOC", "ko": "푸저우", "en": "Fuzhou"},
    {"code": "KHN", "ko": "난창", "en": "Nanchang"},
    {"code": "KWL", "ko": "계림", "en": "Guilin"},
    {"code": "KMG", "ko": "쿤밍", "en": "Kunming"},
    {"code": "LJG", "ko": "리장", "en": "Lijiang"},
    {"code": "SYX", "ko": "산야", "en": "Sanya"},
    {"code": "HAK", "ko": "하이커우", "en": "Haikou"},
    {"code": "CKG", "ko": "충칭", "en": "Chongqing"},
    {"code": "INC", "ko": "은천", "en": "Yinchuan"},
    {"code": "LHW", "ko": "란저우", "en": "Lanzhou"},
    {"code": "URC", "ko": "우루무치", "en": "Urumqi"},
    # 중국 추가 (톈진 등 주요 관문)
    {"code": "TSN", "ko": "톈진", "en": "Tianjin"},
    {"code": "TYN", "ko": "타이위안", "en": "Taiyuan"},
    {"code": "HET", "ko": "후허하오터", "en": "Hohhot"},
    {"code": "SJW", "ko": "스자좡", "en": "Shijiazhuang"},
    {"code": "HFE", "ko": "허페이", "en": "Hefei"},
    {"code": "ZUH", "ko": "주하이", "en": "Zhuhai"},
    {"code": "SWA", "ko": "산터우", "en": "Shantou"},
    {"code": "WNZ", "ko": "원저우", "en": "Wenzhou"},
    {"code": "YIW", "ko": "이우", "en": "Yiwu"},
    {"code": "WUX", "ko": "우시", "en": "Wuxi"},
    {"code": "NTG", "ko": "난퉁", "en": "Nantong"},
    {"code": "JJN", "ko": "취안저우", "en": "Quanzhou"},
    {"code": "XNN", "ko": "시닝", "en": "Xining"},
    {"code": "CZX", "ko": "창저우", "en": "Changzhou"},
    {"code": "DSN", "ko": "오르도스", "en": "Ordos"},
    # 일본
    {"code": "NRT", "ko": "도쿄(나리타)", "en": "Tokyo (Narita)"},
    {"code": "HND", "ko": "도쿄(하네다)", "en": "Tokyo (Haneda)"},
    {"code": "KIX", "ko": "오사카", "en": "Osaka (Kansai)"},
    {"code": "CTS", "ko": "삿포로", "en": "Sapporo"},
    {"code": "FUK", "ko": "후쿠오카", "en": "Fukuoka"},
    {"code": "OKA", "ko": "오키나와", "en": "Okinawa"},
    {"code": "NGO", "ko": "나고야", "en": "Nagoya (Chubu)"},
    {"code": "SDJ", "ko": "센다이", "en": "Sendai"},
    {"code": "NGS", "ko": "나가사키", "en": "Nagasaki"},
    {"code": "KOJ", "ko": "가고시마", "en": "Kagoshima"},
    {"code": "HIJ", "ko": "히로시마", "en": "Hiroshima"},
    # 대만 / 홍콩 / 마카오
    {"code": "TPE", "ko": "타이베이", "en": "Taipei"},
    {"code": "KHH", "ko": "가오슝", "en": "Kaohsiung"},
    {"code": "RMQ", "ko": "타이중", "en": "Taichung"},
    {"code": "HKG", "ko": "홍콩", "en": "Hong Kong"},
    {"code": "MFM", "ko": "마카오", "en": "Macau"},
    # 동남아
    {"code": "HAN", "ko": "하노이", "en": "Hanoi"},
    {"code": "SGN", "ko": "호치민", "en": "Ho Chi Minh City"},
    {"code": "DAD", "ko": "다낭", "en": "Da Nang"},
    {"code": "CXR", "ko": "나트랑", "en": "Nha Trang"},
    {"code": "BKK", "ko": "방콕", "en": "Bangkok"},
    {"code": "HKT", "ko": "푸껫", "en": "Phuket"},
    {"code": "CNX", "ko": "치앙마이", "en": "Chiang Mai"},
    {"code": "USM", "ko": "코사무이", "en": "Koh Samui"},
    {"code": "MNL", "ko": "마닐라", "en": "Manila"},
    {"code": "CEB", "ko": "세부", "en": "Cebu"},
    {"code": "CRK", "ko": "클라크", "en": "Clark"},
    {"code": "KLO", "ko": "보라카이(칼리보)", "en": "Boracay (Kalibo)"},
    {"code": "SIN", "ko": "싱가포르", "en": "Singapore"},
    {"code": "KUL", "ko": "쿠알라룸푸르", "en": "Kuala Lumpur"},
    {"code": "PEN", "ko": "페낭", "en": "Penang"},
    {"code": "LGK", "ko": "랑카위", "en": "Langkawi"},
    {"code": "BKI", "ko": "코타키나발루", "en": "Kota Kinabalu"},
    {"code": "CGK", "ko": "자카르타", "en": "Jakarta"},
    {"code": "DPS", "ko": "발리(덴파사르)", "en": "Bali (Denpasar)"},
    {"code": "VTE", "ko": "비엔티안", "en": "Vientiane"},
    {"code": "PNH", "ko": "프놈펜", "en": "Phnom Penh"},
    {"code": "REP", "ko": "시엠립", "en": "Siem Reap"},
    # 태평양 / 하와이
    {"code": "GUM", "ko": "괌", "en": "Guam"},
    {"code": "SPN", "ko": "사이판", "en": "Saipan"},
    {"code": "HNL", "ko": "호놀룰루", "en": "Honolulu"},
    # 오세아
    {"code": "SYD", "ko": "시드니", "en": "Sydney"},
    {"code": "MEL", "ko": "멜버른", "en": "Melbourne"},
    {"code": "BNE", "ko": "브리즈번", "en": "Brisbane"},
    {"code": "AKL", "ko": "오클랜드", "en": "Auckland"},
    # 몽골 / 중앙아시아
    {"code": "ULN", "ko": "울란바토르", "en": "Ulaanbaatar"},
    {"code": "TAS", "ko": "타슈켄트", "en": "Tashkent"},
    {"code": "ALA", "ko": "알마티", "en": "Almaty"},
    # 러시아
    {"code": "VVO", "ko": "블라디보스토크", "en": "Vladivostok"},
]

# 코드 → 한글 도시명 매핑 (없는 코드는 코드 그대로 표시)
AIRPORT_CITY: dict[str, str] = {a["code"]: a["ko"] for a in AIRPORTS}


def find(code: str) -> dict[str, str] | None:
    """대소문자 구분 없이 코드로 공항 정보 조회."""
    code = code.strip().upper()
    return next((a for a in AIRPORTS if a["code"] == code), None)

"""HTTP 라우터 패키지.

요청 검증·응답 모델만 담당하고, 실제 판단은 services에 위임한다.
실전 주문/승인은 kis·orders·trading 라우터가 live_gate를 거친다.
"""

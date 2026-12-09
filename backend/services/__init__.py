"""도메인 서비스.

핵심 모듈만 골라 보면 전체 흐름을 잡을 수 있다.
  live_gate      실전 승인·무인 모드
  trading        자동매매 한 사이클
  auto_trader    계정별 주기 루프
  paper_orders   주문 접수·한도·로컬/KIS 경로
  balance_plan   예수금 기준 종목당 금액
  auto_pick      시총 상위 후보 + 신호 선정
  recovery       재시작 시 미확정 주문 처리
"""

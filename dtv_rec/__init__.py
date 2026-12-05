"""dtv_rec - servidor de gravação agendada do DTV+ (módulo separado do dtv_tools).

Fala com a TV por adb (conectar, redirecionar a porta 44642, abrir o app) e pela API interna do player, troca de canal,
e grava com `dtv_tools dash-capture` (um processo por gravação). A página web e a API só escutam em 127.0.0.1.
"""
__version__ = "1.6.2"

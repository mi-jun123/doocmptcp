import errno,fcntl,json,os,pathlib,select,subprocess,termios,time,tty
port='/dev/ttyUSB3'
device=(pathlib.Path('/sys/class/tty')/pathlib.Path(port).name/'device').resolve(strict=True)
ancestors=(device,*device.parents)
number=next((p/'bInterfaceNumber').read_text().strip() for p in ancestors if (p/'bInterfaceNumber').is_file())
product=next((p/'product').read_text().strip() for p in ancestors if (p/'product').is_file())
assert number=='02' and product.startswith('RM520N'), 'Unexpected serial port'
owner=subprocess.run(['fuser',port],capture_output=True,text=True,timeout=5)
assert owner.returncode==1 and not owner.stdout.strip() and not owner.stderr.strip(), 'Port busy or ownership unknown'
fd=os.open(port,os.O_RDWR|os.O_NOCTTY|os.O_NONBLOCK)
previous=termios.tcgetattr(fd)
try:
    fcntl.ioctl(fd,termios.TIOCEXCL)
    tty.setraw(fd,termios.TCSANOW)
    attrs=termios.tcgetattr(fd);attrs[2]|=termios.CLOCAL|termios.CREAD;attrs[4]=attrs[5]=termios.B115200
    termios.tcsetattr(fd,termios.TCSANOW,attrs)
    for command in ('AT','AT+CPIN?','AT+CEREG?','AT+C5GREG?','AT+CGATT?','AT+CGACT?','AT+CGPADDR','AT+CGDCONT?','AT+CGCONTRDP','AT+QCFG="usbnet"','AT+QNWINFO','AT+QENG="servingcell"'):
        deadline=time.monotonic()+4;remaining=(command+'\r').encode();data=bytearray();complete=False
        while remaining and time.monotonic()<deadline:
            if select.select([],[fd],[],.1)[1]:
                try:remaining=remaining[os.write(fd,remaining):]
                except BlockingIOError:pass
        if remaining:raise TimeoutError('AT write timeout')
        while time.monotonic()<deadline:
            if select.select([fd],[],[],.1)[0]:
                try:data.extend(os.read(fd,4096))
                except BlockingIOError:continue
                lines=data.decode(errors='replace').replace('\r','').split('\n')
                if any(line.strip() in ('OK','ERROR') or line.startswith('+CME ERROR') for line in lines):
                    complete=True;break
        print(json.dumps({'command':command,'raw':data.decode(errors='replace'),'terminal_response':complete}),flush=True)
        if not complete:raise TimeoutError('AT read timeout; no further queries sent')
finally:
    termios.tcsetattr(fd,termios.TCSANOW,previous)
    print('TTY_RESTORED',termios.tcgetattr(fd)==previous,flush=True)
    fcntl.ioctl(fd,termios.TIOCNXCL);os.close(fd)

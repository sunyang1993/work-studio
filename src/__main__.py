import os,sys,subprocess
sys.argv[0]=os.path.abspath(sys.argv[0])
if sys.argv[1:2]==['--collect']:
    from collector import main as collect_main
    raise SystemExit(collect_main(sys.argv[2:]))
elif sys.argv[1:2] in (['--export'],['--serve'],['--daemon'],['--host'],['--port'],['--prefix'],['-h'],['--help']):
    from desktop import main
    main()
elif sys.argv[1:2]==['--view']:
    sys.argv=sys.argv[:1]
    from desktop import main
    main()
else:
    # Release the Finder launcher so a second click can reopen a closed tab.
    subprocess.Popen([sys.executable,'-I',sys.argv[0],'--view'],start_new_session=True,
                     stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)

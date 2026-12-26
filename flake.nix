{
  description = "ao3ink: send Archive of Our Own stories to an Xteink X4 running CrossPoint";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs = { self, nixpkgs }:
    let
      systems = [ "x86_64-linux" "aarch64-linux" "x86_64-darwin" "aarch64-darwin" ];
      forAll = f: nixpkgs.lib.genAttrs systems (system: f nixpkgs.legacyPackages.${system});
      pyDeps = ps: with ps; [ requests beautifulsoup4 lxml keyring platformdirs pyside6 ];
    in {
      # `nix run` opens the window; `nix run .#cli` is the command line.
      apps = forAll (pkgs: let bin = self.packages.${pkgs.stdenv.hostPlatform.system}.default; in {
        default = { type = "app"; program = "${bin}/bin/ao3ink-gui"; };
        cli = { type = "app"; program = "${bin}/bin/ao3ink"; };
      });

      packages = forAll (pkgs: {
        default = pkgs.python3Packages.buildPythonApplication {
          pname = "ao3ink";
          version = builtins.head (builtins.match ".*__version__ = \"([^\"]+)\".*" (builtins.readFile ./src/ao3ink/__init__.py));
          pyproject = true;
          src = ./.;
          build-system = [ pkgs.python3Packages.setuptools ];
          dependencies = pyDeps pkgs.python3Packages;
          nativeBuildInputs = pkgs.lib.optionals pkgs.stdenv.hostPlatform.isLinux [ pkgs.qt6.wrapQtAppsHook ];
          buildInputs = pkgs.lib.optionals pkgs.stdenv.hostPlatform.isLinux [ pkgs.qt6.qtbase pkgs.qt6.qtwayland ];
          dontWrapQtApps = true;
          preFixup = pkgs.lib.optionalString pkgs.stdenv.hostPlatform.isLinux ''
            makeWrapperArgs+=("''${qtWrapperArgs[@]}")
          '';
          doCheck = false;
          meta = {
            description = "Send Archive of Our Own stories to an Xteink X4 running CrossPoint";
            homepage = "https://github.com/zdcthomas/ao3ink";
            license = pkgs.lib.licenses.mit;
            mainProgram = "ao3ink-gui";
          };
        };
      });

      devShells = forAll (pkgs: {
        default = pkgs.mkShell {
          packages = [
            (pkgs.python3.withPackages (ps: pyDeps ps ++ (with ps; [ pytest pytest-qt ])))
          ];
          shellHook = ''
            export PYTHONPATH="$PWD/src''${PYTHONPATH:+:$PYTHONPATH}"
            export QT_QPA_PLATFORM_PLUGIN_PATH="${pkgs.qt6.qtbase}/${pkgs.qt6.qtbase.qtPluginPrefix}/platforms"
          '';
        };
      });
    };
}

from netbox.plugins import PluginMenuButton, PluginMenuItem

menu_items = (
    PluginMenuItem(
        link="plugins:device_access:devicetypeadapter_list",
        link_text="Соответствия моделей и адаптеров",
        permissions=["device_access.view_devicetypeadapter"],
        buttons=[
            PluginMenuButton(
                link="plugins:device_access:devicetypeadapter_add",
                title="Добавить",
                icon_class="mdi mdi-plus-thick",
                permissions=["device_access.add_devicetypeadapter"],
            )
        ],
    ),
)
